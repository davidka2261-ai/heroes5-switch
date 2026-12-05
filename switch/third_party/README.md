# Third-party sources for the Switch port

These files are not part of upstream `pc_decomp_homm5`; they are verbatim
copies from projects the port needs on Horizon.

## zlib/infback.c

- Project: zlib 1.3.1 (<https://github.com/madler/zlib>)
- File: `infback.c`, unmodified
- License: zlib (see `upstream/pc_decomp_homm5/reference/zlib/LICENSE`)

Upstream vendors only an inflate/crc32 subset for its PC tests
(`reference/zlib/VERSION.txt`), but `android/host/zlib_native.c` uses the
`inflateBack*` entry points for the resource loader, and Horizon has no system
zlib.  The file is compiled against the headers in `reference/zlib` so both
halves come from the same zlib release.
