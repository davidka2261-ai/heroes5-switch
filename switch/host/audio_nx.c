/* [audio] Output sink for the DirectSound mixer.
 *
 * dsound.c mixes every playing buffer, resamples to 48 kHz stereo and calls
 * the weak `void_audio_output(frames, count)` in MIX_CHUNK (480 frame = 10 ms)
 * steps.  On Android that goes to AAudio; here it goes to the console's audio
 * output, which is exactly 48 kHz / 2 channels / PCM16, so no conversion is
 * needed.
 *
 * Device handling: current libnx firmware opens the default output inside
 * audoutInitialize(), so calling audoutOpenAudioOut() with our own parameters
 * fails (observed 0xD401 on this console).  The code therefore takes whatever
 * the system reports, starts it if it is stopped, and only falls back to
 * OpenAudioOut when no device is active at all.  Every step logs its result
 * once, so a silent game can be diagnosed from the log alone.
 *
 * Smoothness: the mixer wakes every 10 ms on its own thread, so the queue has
 * to survive a late wake.  EIGHT 10 ms buffers give ~80 ms of cushion; a
 * shorter queue crackled in testing.  The mixer thread also pins itself off
 * core 0, which the guest keeps busy -- dsound.c's mixer_cores() sets "all
 * cores" at thread start, undoing the port's own placement, so it is redone
 * here from the mixer thread itself. */
#define _GNU_SOURCE
#include "host.h"
#include <switch.h>
#include <sched.h>
#include <string.h>
#include <stdint.h>

#define H5_AUDIO_BUFFERS 8
#define H5_AUDIO_FRAMES 480            /* one mixer chunk: 10 ms at 48 kHz */
#define H5_AUDIO_BYTES 0x1000          /* the API wants 0x1000-aligned buffers */

typedef struct {
    AudioOutBuffer buf;
    uint8_t pcm[H5_AUDIO_BYTES] __attribute__((aligned(0x1000)));
    int busy;
} h5_audio_slot;

static h5_audio_slot h5_audio_slots[H5_AUDIO_BUFFERS];

/* Two chunks of slack for a mixer wake that arrives before the system has
 * released a buffer: the data is kept instead of dropped. */
#define H5_AUDIO_STAGE 2
static int16_t h5_audio_stage[H5_AUDIO_STAGE][H5_AUDIO_FRAMES * 2];
static unsigned h5_audio_stage_first, h5_audio_stage_count;
static uint32_t h5_audio_stage_len[H5_AUDIO_STAGE];
static int h5_audio_started, h5_audio_ready;
static unsigned h5_audio_appends, h5_audio_failures, h5_audio_starved, h5_audio_starved_logged;

/* Keep the mixer off core 0: the guest's single instruction stream saturates
 * it, and a delayed mixer wake is exactly what starves the audio queue. */
static void h5_audio_pin(void)
{
    s32 ideal = -1;
    u64 mask = 0;
    Handle self = threadGetCurHandle();
    if (!self || R_FAILED(svcGetThreadCoreMask(&ideal, &mask, self))) return;
    u64 want = mask & ~1ull;              /* every allowed core but 0 */
    if (!want) return;
    Result rc = svcSetThreadCoreMask(self, -1, want);
    void_log("[audio] mixer pinned to mask %llX (rc %08X)", (unsigned long long)want, (unsigned)rc);
}

static void h5_audio_open(void)
{
    h5_audio_started = 1;
    h5_audio_pin();
    Result rc = audoutInitialize();
    if (R_FAILED(rc)) {
        void_log("[audio] audoutInitialize failed %08X", (unsigned)rc);
        return;
    }
    u32 rate = audoutGetSampleRate();
    u32 channels = audoutGetChannelCount();
    PcmFormat format = audoutGetPcmFormat();
    AudioOutState state = audoutGetDeviceState();
    void_log("[audio] device: %u Hz, %u ch, format %d, state %d",
             (unsigned)rate, (unsigned)channels, (int)format, (int)state);

    if (!channels || !rate) {
        /* No implicit device: ask for the format the mixer produces. */
        char name[0x100] = { 0 };
        u32 orate = 0, och = 0;
        PcmFormat ofmt = PcmFormat_Invalid;
        AudioOutState ostate = AudioOutState_Stopped;
        rc = audoutOpenAudioOut(NULL, name, 48000, 2, &orate, &och, &ofmt, &ostate);
        void_log("[audio] audoutOpenAudioOut -> %08X (%u Hz, %u ch, format %d)",
                 (unsigned)rc, (unsigned)orate, (unsigned)och, (int)ofmt);
        if (R_FAILED(rc)) {
            void_log("[audio] no audio output; the game stays silent");
            audoutExit();
            return;
        }
        rate = orate; channels = och; format = ofmt; state = ostate;
    }
    if (state == AudioOutState_Stopped) {
        rc = audoutStartAudioOut();
        void_log("[audio] audoutStartAudioOut -> %08X", (unsigned)rc);
        if (R_FAILED(rc)) {
            audoutExit();
            return;
        }
    }
    for (int i = 0; i < H5_AUDIO_BUFFERS; ++i) {
        h5_audio_slots[i].buf.next = NULL;
        h5_audio_slots[i].buf.buffer = h5_audio_slots[i].pcm;
        h5_audio_slots[i].buf.buffer_size = H5_AUDIO_BYTES;
        h5_audio_slots[i].buf.data_size = 0;
        h5_audio_slots[i].buf.data_offset = 0;
        h5_audio_slots[i].busy = 0;
    }
    if (rate != 48000 || channels != 2 || format != PcmFormat_Int16)
        void_log("[audio] output is %u Hz, %u ch, format %d: expect distortion",
                 (unsigned)rate, (unsigned)channels, (int)format);
    h5_audio_ready = 1;
    void_log("[audio] ready: %d x %u frames (%.0f ms)", H5_AUDIO_BUFFERS, H5_AUDIO_FRAMES,
             1000.0 * H5_AUDIO_BUFFERS * H5_AUDIO_FRAMES / 48000.0);
}

/* Take back the buffers the system has finished playing (never blocks). */
static void h5_audio_reclaim(void)
{
    for (;;) {
        AudioOutBuffer *released = NULL;
        u32 count = 0;
        Result rc = audoutGetReleasedAudioOutBuffer(&released, &count);
        if (R_FAILED(rc) || !released) return;
        for (AudioOutBuffer *b = released; b; ) {
            AudioOutBuffer *next = b->next;
            for (int i = 0; i < H5_AUDIO_BUFFERS; ++i)
                if (&h5_audio_slots[i].buf == b) h5_audio_slots[i].busy = 0;
            b = next;
        }
    }
}

static int h5_audio_append(const int16_t *frames, uint32_t count)
{
    for (int i = 0; i < H5_AUDIO_BUFFERS; ++i) {
        if (h5_audio_slots[i].busy) continue;
        memcpy(h5_audio_slots[i].pcm, frames, (size_t)count * 4u);
        h5_audio_slots[i].buf.next = NULL;      /* the kernel chains released buffers */
        h5_audio_slots[i].buf.data_size = (u64)count * 4u;
        h5_audio_slots[i].busy = 1;
        Result rc = audoutAppendAudioOutBuffer(&h5_audio_slots[i].buf);
        if (R_FAILED(rc)) {
            h5_audio_slots[i].busy = 0;
            if (h5_audio_failures++ < 4)
                void_log("[audio] append failed %08X", (unsigned)rc);
            return 0;
        }
        if (h5_audio_appends++ == 0) void_log("[audio] first buffer queued");
        return 1;
    }
    return 0;
}

static unsigned h5_audio_free_slots(void)
{
    unsigned free_slots = 0;
    for (int i = 0; i < H5_AUDIO_BUFFERS; ++i) if (!h5_audio_slots[i].busy) ++free_slots;
    return free_slots;
}

/* Contract (dsound.c): "returns how many frames its device queue could take at
 * once".  The mixer keeps mixing and submitting while that is >= one chunk, so
 * answering "one chunk" every time made it mix (and therefore consume) a chunk
 * it then had to throw away on every wake -- an audible skip.  Return the
 * remaining capacity instead. */
uint32_t void_audio_output(const int16_t *frames, uint32_t count)
{
    if (!h5_audio_started) h5_audio_open();
    if (!h5_audio_ready || !frames || !count) return 0;
    if (count > H5_AUDIO_FRAMES) count = H5_AUDIO_FRAMES;
    h5_audio_reclaim();

    /* Anything held back from an earlier wake goes out first. */
    while (h5_audio_stage_count) {
        if (!h5_audio_append(h5_audio_stage[h5_audio_stage_first], h5_audio_stage_len[h5_audio_stage_first])) break;
        h5_audio_stage_first = (h5_audio_stage_first + 1u) % H5_AUDIO_STAGE;
        --h5_audio_stage_count;
    }

    if (!h5_audio_append(frames, count)) {
        if (h5_audio_stage_count < H5_AUDIO_STAGE) {
            unsigned at = (h5_audio_stage_first + h5_audio_stage_count) % H5_AUDIO_STAGE;
            memcpy(h5_audio_stage[at], frames, (size_t)count * 4u);
            h5_audio_stage_len[at] = count;
            ++h5_audio_stage_count;
        } else if (++h5_audio_starved % 600 == 1) {
            void_log("[audio] queue full: %u drops so far", h5_audio_starved);
        }
        return 0;
    }
    /* Capacity left after this chunk, in frames. */
    return h5_audio_free_slots() * H5_AUDIO_FRAMES;
}
