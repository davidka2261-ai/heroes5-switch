/* wininet.dll: the game never needs the internet.
 *
 * UbiStats.dll probes for connectivity during startup.  Heroes V on the
 * Switch is single-player only and talks to no Ubisoft service, so every
 * WinINet entry point answers "offline": the connection check returns FALSE
 * and opening a handle or an URL fails, which is exactly what UbiStats sees
 * on a machine without a network.  Without these shims the first call traps
 * in the unimplemented-import handler and aborts the game.
 *
 * This file is part of the Switch port, not of upstream. */
#include "host.h"

#define WININET "wininet.dll"

/* BOOL InternetGetConnectedState(LPDWORD lpdwFlags, DWORD dwReserved) */
WINAPI_EXPORT(WININET, InternetGetConnectedState, 2)
{
    (void)ARG(0); (void)ARG(1);
    return 0;                       /* no connection: continue offline */
}

/* HINTERNET InternetOpenA(LPCSTR agent, DWORD access, LPCSTR proxy,
 *                         LPCSTR bypass, DWORD flags) */
WINAPI_EXPORT(WININET, InternetOpenA, 5)
{
    (void)ARG(0); (void)ARG(1); (void)ARG(2); (void)ARG(3); (void)ARG(4);
    return 0;
}

/* HINTERNET InternetOpenUrlA(HINTERNET, LPCSTR, LPCSTR, DWORD, DWORD, DWORD) */
WINAPI_EXPORT(WININET, InternetOpenUrlA, 6)
{
    (void)ARG(0); (void)ARG(1); (void)ARG(2); (void)ARG(3); (void)ARG(4); (void)ARG(5);
    return 0;
}

/* BOOL InternetCloseHandle(HINTERNET) */
WINAPI_EXPORT(WININET, InternetCloseHandle, 1)
{
    (void)ARG(0);
    return 1;
}

/* BOOL InternetGetLastResponseInfoA(LPDWORD, LPSTR, LPDWORD) */
WINAPI_EXPORT(WININET, InternetGetLastResponseInfoA, 3)
{
    (void)ARG(0); (void)ARG(1); (void)ARG(2);
    return 0;
}

/* INTERNET_STATUS_CALLBACK InternetSetStatusCallback(HINTERNET, callback) */
WINAPI_EXPORT(WININET, InternetSetStatusCallback, 2)
{
    (void)ARG(0); (void)ARG(1);
    return 0;                       /* no previous callback */
}

/* DWORD InternetSetFilePointer(HINTERNET, LONG, LPVOID, DWORD) */
WINAPI_EXPORT(WININET, InternetSetFilePointer, 4)
{
    (void)ARG(0); (void)ARG(1); (void)ARG(2); (void)ARG(3);
    return 0xFFFFFFFFu;             /* INVALID_SET_FILE_POINTER */
}

/* BOOL InternetCrackUrlA(LPCSTR, DWORD, DWORD, LPURL_COMPONENTSA) */
WINAPI_EXPORT(WININET, InternetCrackUrlA, 4)
{
    (void)ARG(0); (void)ARG(1); (void)ARG(2); (void)ARG(3);
    return 0;
}

/* BOOL InternetCanonicalizeUrlA(LPCSTR, LPSTR, LPDWORD, DWORD) */
WINAPI_EXPORT(WININET, InternetCanonicalizeUrlA, 4)
{
    (void)ARG(0); (void)ARG(1); (void)ARG(2); (void)ARG(3);
    return 0;
}

/* BOOL InternetQueryOptionA(HINTERNET, DWORD, LPVOID, LPDWORD) */
WINAPI_EXPORT(WININET, InternetQueryOptionA, 4)
{
    (void)ARG(0); (void)ARG(1); (void)ARG(2); (void)ARG(3);
    return 0;
}

/* BOOL InternetSetOptionExA(HINTERNET, DWORD, LPVOID, DWORD, DWORD) */
WINAPI_EXPORT(WININET, InternetSetOptionExA, 5)
{
    (void)ARG(0); (void)ARG(1); (void)ARG(2); (void)ARG(3); (void)ARG(4);
    return 0;
}

/* BOOL InternetQueryDataAvailable(HINTERNET, LPDWORD, DWORD, DWORD_PTR) */
WINAPI_EXPORT(WININET, InternetQueryDataAvailable, 4)
{
    (void)ARG(0); (void)ARG(1); (void)ARG(2); (void)ARG(3);
    return 0;
}

/* BOOL InternetWriteFile(HINTERNET, const void *, DWORD, LPDWORD) */
WINAPI_EXPORT(WININET, InternetWriteFile, 4)
{
    (void)ARG(0); (void)ARG(1); (void)ARG(2); (void)ARG(3);
    return 0;
}

/* BOOL InternetReadFile(HINTERNET, LPVOID, DWORD, LPDWORD) */
WINAPI_EXPORT(WININET, InternetReadFile, 4)
{
    (void)ARG(0); (void)ARG(1); (void)ARG(2); (void)ARG(3);
    return 0;
}
