/* OrthoStudio XP, Copyright (C) 2026 radioharris. Free software under the GNU GPL: see LICENSE.
 * Additional terms (GPL v3 section 7) apply to radioharris's material in this file: see NOTICE. */

/*
 * OrthoStudio XP Live's X-Plane plugin: while X-Plane loads a flight, it waits until the ortho around the
 * start is built. AutoOrtho gets that wait from being a filesystem. OrthoStudio XP Live serves real
 * files, so it asks X-Plane from the inside.
 *
 * X-Plane loads a flight's aircraft before its scenery, and tells plugins as it goes: PLANE_LOADED,
 * then FMOD_BANK_LOADED and LIVERY_LOADED. It reads no scenery before these.
 * - At PLANE_LOADED, the plugin tells the streamer where the flight starts, so that it builds while
 *   the aircraft loads.
 * - At the radio's FMOD_BANK_LOADED and at LIVERY_LOADED, it waits for the streamer to say that
 *   every texture X-Plane will read there is built. It asks every ASK_EVERY_S over UDP on
 *   127.0.0.1:LIVE_PORT, with the flight's date, which sets the photos' season.
 * - A new flight with the same aircraft loads no aircraft, so none of these messages come: X-Plane
 *   12.4.3 calls no plugin at all between the click on Fly and the scenery's reading. Live pauses
 *   X-Plane itself there (orthostudio/live/pause.py) and shows its own loading window. Message 115,
 *   which the plugin once held at, is XPLM_MSG_WEATHER_DELIVERED (SDK 4.4.0): 12.4.4 sends it as a
 *   flight's weather is delivered, before its scenery, but at every change of weather too.
 * - On Windows, as X-Plane starts, it asks Windows not to "ghost" X-Plane's windows: while Live
 *   keeps X-Plane paused, a click on it would grey it as "Not Responding" and offer to close it
 *   (DisableProcessWindowsGhosting, which only the process itself can ask, 2026-11-01).
 *
 * Every message X-Plane sends is noted in Log.txt ("OrthoStudio XP Live: message 115 (1)"). X-Plane's
 * main thread writes Log.txt, so the notes fall in order among X-Plane's own lines, such as
 * "Init dat_p0" and the DSF loads. X-Plane sends nothing when it starts reading the scenery.
 *
 * While it waits, X-Plane's window is not redrawn: at a flight change it still shows the Flight
 * Configuration screen. So the plugin shows its own loading window with what the streamer says:
 * where, and how many textures are left. It is Cocoa on the Mac (live_panel.m), Win32 on Windows
 * (live_panel_win.c), X11 on Linux (live_panel_x11.c), each with the functions declared below. On
 * Windows the wait also tells the system, every ASK_EVERY_S, that X-Plane's thread is alive
 * (live_panel_tick): without it Windows greys X-Plane's window as "Not Responding" after 5 s.
 *
 * It never holds X-Plane for nothing:
 * - no streamer: nothing answers and X-Plane goes on;
 * - the streamer stops while X-Plane waits (an error, Ctrl-C): its port closes, X-Plane goes on at
 *   once, and Log.txt says so;
 * - a livery change in flight: the streamer says go at once;
 * - no time limit otherwise, as long as the streamer answers: a start with sharp zooms takes more
 *   than the five minutes it once allowed (a user, 2026-09-27). The streamer itself lets X-Plane go
 *   when nothing has downloaded for a minute (no internet), and Stop in the Live window does too.
 *
 * In flight, every second, it asks whether the streamer has a notice for the pilot ("LIVE1 NOTE id
 * text": no mesh here, the region to install), which a small panel shows with its cross (the
 * loading window's file); "LIVE1 NONE": none. It offered a reload of the scenery too, for the
 * 8192 px textures built after a start, until a test showed that X-Plane's reload does not read
 * again the textures it holds (2026-09-27).
 *
 * A jump in flight, asked in the Live window (orthostudio/live/jump.py), comes as the answer to an
 * ask: "LIVE1 JUMP lat lon track". The plugin then holds X-Plane for the destination as at a start
 * ("LIVE1 HOLD lat lon jump day=N utc=S"), its loading window saying so, and on Live's go moves the
 * aircraft there (move_to), its height, speeds and attitude kept, on the track Live gives.
 * "LIVE1 STAY ground" calls the jump off (the ground there too high for the aircraft), and without
 * Live's word the aircraft stays too. Each ask says what Live needs to refuse a jump it cannot do:
 * "jump=1" (this plugin can jump), "air=1" (in flight), "paused=", "replay=", and "net=1" while an
 * online network's client is loaded (xPilot, swift), whose rules forbid moving the aircraft. The
 * jump may name the plan's next point ("dir=TRL"): once there, the plugin makes a DIRECT TO to it
 * in the aircraft's own FMS where direct_to.txt knows the aircraft, pressing its keys
 * (direct_to_*), and the asks after say what came of it ("dirto=ok", "stopped", "none"). The same
 * jumps can be asked from X-Plane's Plugins menu, "OrthoStudio XP Live" (jump_menu): each item
 * greyed until Live's answer to an ask says it can be made ("LIVE1 MENU tod point minutes=47": the
 * minutes within the plan's end), and for MENU_QUIET_S after a click; the next ask names the one
 * clicked ("want=tod", "want=minutes:30"), which Live makes as from its window.
 *
 * On a Mac, orthostudio/live/plugin.py builds it with clang; the Windows and Linux plugins are built
 * ahead (tools/live/plugin_builds.py) and kept with the sources. It declares the few XPLM functions
 * it uses itself, so the SDK is not needed: X-Plane gives them to the plugin as it loads it on
 * Linux; on Windows an import library made from XPLM_64.def does, and on the Mac a stub of X-Plane's
 * XPLM framework made from the same list.
 */

#ifdef _WIN32
#define WIN32_LEAN_AND_MEAN
#include <winsock2.h>
#include <windows.h>
#endif
#include <errno.h>
#include <math.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#ifndef _WIN32
#include <arpa/inet.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <unistd.h>
#endif

#ifdef _WIN32
#define PLUGIN_API __declspec(dllexport)
#else
#define PLUGIN_API __attribute__((visibility("default")))
#endif

typedef void *XPLMDataRef;
typedef int XPLMPluginID;
typedef float (*XPLMFlightLoop_f)(float inElapsedSinceLastCall, float inElapsedTimeSinceLastFlightLoop,
                                  int inCounter, void *inRefcon);
extern XPLMDataRef XPLMFindDataRef(const char *inDataRefName);
extern double XPLMGetDatad(XPLMDataRef inDataRef);
extern int XPLMGetDatai(XPLMDataRef inDataRef);
extern float XPLMGetDataf(XPLMDataRef inDataRef);
extern int XPLMGetDatavf(XPLMDataRef inDataRef, float *outValues, int inOffset, int inMax);
extern void XPLMSetDatad(XPLMDataRef inDataRef, double inValue);
extern void XPLMSetDataf(XPLMDataRef inDataRef, float inValue);
extern void XPLMSetDatavf(XPLMDataRef inDataRef, float *inValues, int inoffset, int inCount);
extern void XPLMWorldToLocal(double inLatitude, double inLongitude, double inAltitude, double *outX, double *outY,
                             double *outZ);
extern XPLMPluginID XPLMFindPluginBySignature(const char *inSignature);
extern int XPLMGetDatab(XPLMDataRef inDataRef, void *outValue, int inOffset, int inMaxBytes);
typedef void *XPLMCommandRef;
extern XPLMCommandRef XPLMFindCommand(const char *inName);
extern void XPLMCommandOnce(XPLMCommandRef inCommand);
extern int XPLMIsPluginEnabled(XPLMPluginID inPluginID);
extern void XPLMDebugString(const char *inString);
extern void XPLMRegisterFlightLoopCallback(XPLMFlightLoop_f inFlightLoop, float inInterval, void *inRefcon);
extern void XPLMUnregisterFlightLoopCallback(XPLMFlightLoop_f inFlightLoop, void *inRefcon);
extern void XPLMGetSystemPath(char *outSystemPath);
extern void XPLMEnableFeature(const char *inFeature, int inEnable);
typedef void *XPLMMenuID;
typedef void (*XPLMMenuHandler_f)(void *inMenuRef, void *inItemRef);
extern XPLMMenuID XPLMFindPluginsMenu(void);
extern XPLMMenuID XPLMCreateMenu(const char *inName, XPLMMenuID inParentMenu, int inParentItem,
                                 XPLMMenuHandler_f inHandler, void *inMenuRef);
extern int XPLMAppendMenuItem(XPLMMenuID inMenu, const char *inItemName, void *inItemRef, int inIgnored);
extern void XPLMEnableMenuItem(XPLMMenuID inMenu, int inIndex, int inEnabled);
extern void XPLMSetMenuItemName(XPLMMenuID inMenu, int inIndex, const char *inItemName, int inIgnored);
extern void XPLMRemoveMenuItem(XPLMMenuID inMenu, int inIndex);
extern void XPLMDestroyMenu(XPLMMenuID inMenuID);

#define XPLM_PLUGIN_XPLANE 0
#define XPLM_NO_PLUGIN_ID (-1)
#define XPLM_MSG_PLANE_LOADED 102
#define XPLM_MSG_LIVERY_LOADED 108
#define XPLM_MSG_FMOD_BANK_LOADED 112
#define XPLM_RADIO_BANK 1

/* Settable at build time (-D...), which the tests use. */
#ifndef LIVE_PORT
#define LIVE_PORT 49250
#endif
#ifndef ASK_EVERY_S
#define ASK_EVERY_S 0.25
#endif
#ifndef NO_STREAMER_S
#define NO_STREAMER_S 1.0 /* nothing answered at all: no streamer */
#endif
#ifndef SILENT_S
#define SILENT_S 5.0 /* it answered, then stopped */
#endif
#ifndef ALONE_S
#define ALONE_S 0.5 /* at X-Plane's start: how long a streamer may take to answer that it is there */
#endif
#define NOTE_EVERY_S 1.0f /* in flight: whether the streamer has a notice */

/* The loading window and the notice (live_panel.m, live_panel_win.c, live_panel_x11.c). */
void live_panel_show(const char *what, const char *progress, double fraction);
void live_panel_hide(void);
void live_note_show(const char *text, int french); /* the notice, with its cross */
void live_note_hide(void);
int live_note_closed(void); /* 1: its cross clicked since the last call */
#ifdef __APPLE__
static void live_panel_tick(void) {}
static void live_panels_close(void) {
    live_panel_hide();
    live_note_hide();
}
#else
void live_panel_tick(void);   /* while X-Plane waits, every ASK_EVERY_S at most */
void live_panels_close(void); /* the plugin stops: both gone, and what drew them */
#endif

/* The socket to the streamer: Winsock's on Windows, where a UDP port nobody listens on comes back
   as WSAECONNRESET at the next receive (ECONNREFUSED elsewhere). It never blocks: the waits are
   timed by wait_for. */
#ifdef _WIN32
typedef SOCKET live_socket;
#define NO_SOCKET INVALID_SOCKET
#define close_socket closesocket
static int refused(void) {
    int e = WSAGetLastError();
    return e == WSAECONNRESET || e == WSAECONNREFUSED;
}
static int winsock = 0; /* WSAStartup done */
#else
typedef int live_socket;
#define NO_SOCKET (-1)
#define close_socket close
static int refused(void) { return errno == ECONNREFUSED; }
#endif

static live_socket sock = NO_SOCKET;
static int holding = 0; /* hold() runs: on Windows X-Plane's window may be handed a message
                           meanwhile (live_panel_tick), which may come back here */
static int flights = 0; /* flights whose aircraft has loaded */
static XPLMDataRef lat_ref, lon_ref;
static XPLMDataRef day_ref; /* the flight's date: its day of the year, from 0 */
static XPLMDataRef utc_ref; /* ... and its UTC time, in seconds */
static int noted = 0, closed_note = 0; /* the notice shown (its id), and the last one closed */
static int french = 0; /* the Live window's language, which each answer says: its words in X-Plane */
static char note[160]; /* its words */
/* A jump: what the plugin tells Live of the aircraft, and what it moves (move_to) */
static XPLMDataRef ground_ref, paused_ref, replay_ref, ele_ref;
static XPLMDataRef x_ref, y_ref, z_ref, vx_ref, vy_ref, vz_ref, q_ref, psi_ref, theta_ref, phi_ref;
static int jumping = 0;     /* a jump's hold runs: the loading window says so */
static void direct_to_start(const char *point); /* a DIRECT TO in the FMS, after a jump */
static void direct_to_step(double t);           /* its next key, every frame */
static char dt_said[12];                        /* what came of the last: "ok", "stopped", "none" */
static int dt_at = -1;                          /* its step running in direct_to.txt's block, -1: none */
static char stay_why[32];   /* why Live called a jump off ("LIVE1 STAY ground") */

static double now(void) {
#ifdef _WIN32
    static LARGE_INTEGER hz;
    LARGE_INTEGER t;
    if (hz.QuadPart == 0) QueryPerformanceFrequency(&hz);
    QueryPerformanceCounter(&t);
    return (double)t.QuadPart / (double)hz.QuadPart;
#else
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec / 1e9;
#endif
}

static void pause_for(double s) {
#ifdef _WIN32
    if (s > 0) Sleep((DWORD)(s * 1000.0 + 0.5));
#else
    struct timespec ts;
    if (s <= 0) return;
    ts.tv_sec = (time_t)s;
    ts.tv_nsec = (long)((s - (double)ts.tv_sec) * 1e9);
    nanosleep(&ts, NULL);
#endif
}

static int never_blocks(live_socket s) {
#ifdef _WIN32
    u_long on = 1;
    return ioctlsocket(s, FIONBIO, &on) == 0;
#else
    int flags = fcntl(s, F_GETFL, 0);
    return flags >= 0 && fcntl(s, F_SETFL, flags | O_NONBLOCK) == 0;
#endif
}

/* Up to `seconds` for something to read, or an error to collect: > 0 then, 0 if none came. poll,
   not select, off Windows: X-Plane may hold more files open than select's sets have room for. */
static int wait_for(live_socket s, double seconds) {
#ifdef _WIN32
    fd_set readable, failed;
    struct timeval tv;
    FD_ZERO(&readable);
    FD_ZERO(&failed);
    FD_SET(s, &readable);
    FD_SET(s, &failed);
    tv.tv_sec = (long)seconds;
    tv.tv_usec = (long)((seconds - (double)tv.tv_sec) * 1e6);
    return select(0, &readable, NULL, &failed, &tv);
#else
    struct pollfd p;
    int ms = (int)(seconds * 1000.0 + 0.999);
    p.fd = s;
    p.events = POLLIN;
    p.revents = 0;
    return poll(&p, 1, ms < 1 ? 1 : ms);
#endif
}

/* What is there to read now, without waiting: its length, or < 0 (nothing, or an error). */
static long recv_now(live_socket s, char *buf, size_t size) {
#ifdef _WIN32
    return recv(s, buf, (int)size, 0);
#else
    return (long)recv(s, buf, size, 0);
#endif
}

static void send_line(live_socket s, const char *line) {
#ifdef _WIN32
    send(s, line, (int)strlen(line), 0);
#else
    send(s, line, strlen(line), 0);
#endif
}

#if defined(__MINGW32__)
static void say(const char *fmt, ...) __attribute__((format(gnu_printf, 1, 2)));
#elif defined(__GNUC__) || defined(__clang__)
static void say(const char *fmt, ...) __attribute__((format(printf, 1, 2)));
#endif
static void say(const char *fmt, ...) {
    char text[300], line[330];
    va_list ap;
    va_start(ap, fmt);
    vsnprintf(text, sizeof text, fmt, ap);
    va_end(ap);
    snprintf(line, sizeof line, "OrthoStudio XP Live: %s\n", text);
    XPLMDebugString(line);
}

/* The numbers on Live's line, written and read here, never through printf or scanf: those follow
   the process's locale, which another plugin may set to a decimal comma ("45,5"). A dot always;
   no exponent, NaN or infinity, which Live never sends. */
static void put_number(char *out, size_t size, double v, int decimals) {
    long long scale = 1, r;
    int i;
    for (i = 0; i < decimals; i++) scale *= 10;
    if (!(v >= -1e9 && v <= 1e9)) v = 0.0; /* nothing the plugin sends is that big, nor NaN */
    r = (long long)(fabs(v) * (double)scale + 0.5);
    if (decimals > 0)
        snprintf(out, size, "%s%lld.%0*lld", v < 0 && r > 0 ? "-" : "", r / scale, decimals, r % scale);
    else
        snprintf(out, size, "%s%lld", v < 0 && r > 0 ? "-" : "", r);
}

/* A number at p ("-45.125"): 1 and its value, `end` past it; 0 for anything else. */
static int get_number(const char *p, double *v, const char **end) {
    double whole = 0.0, part = 0.0, scale = 1.0;
    int sign = 1, digits = 0;
    if (*p == '-' || *p == '+') sign = *p++ == '-' ? -1 : 1;
    for (; *p >= '0' && *p <= '9' && digits < 15; p++, digits++) whole = whole * 10.0 + (*p - '0');
    if (*p == '.')
        for (p++; *p >= '0' && *p <= '9'; p++)
            if (scale < 1e15) part = part * 10.0 + (*p - '0'), scale *= 10.0, digits++;
    if (digits == 0 || (*p >= '0' && *p <= '9')) return 0;
    *v = sign * (whole + part / scale);
    if (end) *end = p;
    return 1;
}

/* A text cut by snprintf ended on a whole character: a UTF-8 character cut in two taken out. */
static void utf8_whole(char *s) {
    size_t n = strlen(s), i = n, want;
    while (i > 0 && n - i < 4 && ((unsigned char)s[i - 1] & 0xC0) == 0x80) i--;
    if (i == 0 || ((unsigned char)s[i - 1] & 0x80) == 0) return; /* ASCII last: whole */
    want = ((unsigned char)s[i - 1] & 0xE0) == 0xC0 ? 2 : ((unsigned char)s[i - 1] & 0xF0) == 0xE0 ? 3 : 4;
    if (n - (i - 1) < want) s[i - 1] = 0;
}

static live_socket open_socket(void) {
    struct sockaddr_in addr;
    live_socket s = socket(AF_INET, SOCK_DGRAM, 0);
    if (s == NO_SOCKET) return NO_SOCKET;
    memset(&addr, 0, sizeof addr);
    addr.sin_family = AF_INET;
    addr.sin_port = htons(LIVE_PORT);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    /* Connected: a port nobody listens on shows as refused at once. */
    if (connect(s, (struct sockaddr *)&addr, sizeof addr) != 0 || !never_blocks(s)) {
        close_socket(s);
        return NO_SOCKET;
    }
    return s;
}

#define READS_AT_ONCE 64 /* datagrams read in one go at most: a flood never holds X-Plane */

static void drain(void) {
    char buf[256];
    int k = 0;
    while (k++ < READS_AT_ONCE && recv_now(sock, buf, sizeof buf) >= 0) {
    }
}

/* What the streamer says while X-Plane waits: "LIVE1 WAIT n=12 b=4 p=450 s=23 mbs=15.2 lang=en at=LFBO runway
   14L" is 12 textures left, 4 of them with all their photos, being built (b=, the rest waiting for
   theirs: all of them, "every photo in" instead of the rate), 45.0 % of the work done, 23 s since
   the start was known, downloading at 15.2 MB/s, the Live window's language (the words shown take
   it), and where (the rest of the line, in that language). "night=7": 7 of the textures left are
   night ones (a start at night, after 2026-11-11; an older streamer says none). "sq=36": 36
   squares round the start whose files are not made yet, which X-Plane waits for too (after
   2026-11-19; an older streamer says none). */
struct state {
    int left, building, permille, secs;
    double mbs;
    char where[128];
    int night, squares;
};

static void parse_wait(char *p, struct state *st) {
    while (*p) {
        while (*p == ' ') p++;
        if (strncmp(p, "at=", 3) == 0) {
            if (p[3]) {
                snprintf(st->where, sizeof st->where, "%s", p + 3);
                utf8_whole(st->where);
            }
            return;
        }
        if (sscanf(p, "n=%d", &st->left) != 1 && sscanf(p, "b=%d", &st->building) != 1 &&
            sscanf(p, "night=%d", &st->night) != 1 && sscanf(p, "sq=%d", &st->squares) != 1 &&
            sscanf(p, "p=%d", &st->permille) != 1 &&
            sscanf(p, "s=%d", &st->secs) != 1 &&
            !(strncmp(p, "mbs=", 4) == 0 && get_number(p + 4, &st->mbs, NULL)) &&
            *p >= '0' && *p <= '9')
            st->left = atoi(p); /* "LIVE1 WAIT 12": the count alone */
        while (*p && *p != ' ') p++;
    }
}

/* "lang=fr" or "lang=en" in an answer of the streamer: the Live window's language. */
static void language_of(const char *answer) {
    const char *l = strstr(answer, " lang=");
    if (l) french = strncmp(l + 6, "fr", 2) == 0;
}

/* Sends `line` and waits up to `wait_s` for an answer. Returns 1 for go, 2 for stay (a jump
   called off, why in stay_why), 0 for wait, -1 for no answer yet, -2 if nothing listens (no
   streamer). */
static int ask(const char *line, double wait_s, struct state *st) {
    char buf[256];
    double until = now() + wait_s;
    drain();
    send_line(sock, line);
    for (;;) {
        double rest = until - now();
        long n;
        if (rest <= 0) return -1;
        if (wait_for(sock, rest) <= 0) continue; /* none yet: rest is over, or a signal came */
        n = recv_now(sock, buf, sizeof buf - 1);
        if (n < 0) return refused() ? -2 : -1;
        buf[n] = 0;
        if (sscanf(buf, "LIVE1 GO %d", &st->left) == 1) return 1;
        if (strncmp(buf, "LIVE1 STAY", 10) == 0) {
            if (sscanf(buf + 10, " %31s", stay_why) != 1) snprintf(stay_why, sizeof stay_why, "?");
            return 2;
        }
        if (strncmp(buf, "LIVE1 WAIT ", 11) == 0) {
            language_of(buf);
            parse_wait(buf + 11, st);
            return 0;
        }
    }
}

static int position(double *lat, double *lon) {
    *lat = XPLMGetDatad(lat_ref);
    *lon = XPLMGetDatad(lon_ref);
    /* 0, 0 while X-Plane starts up; finite numbers only */
    return isfinite(*lat) && isfinite(*lon) && !(*lat == 0.0 && *lon == 0.0);
}

static void tell_start(void) {
    char line[96], a[32], b[32];
    double lat, lon;
    if (sock == NO_SOCKET || !position(&lat, &lon)) return;
    put_number(a, sizeof a, lat, 6), put_number(b, sizeof b, lon, 6);
    snprintf(line, sizeof line, "LIVE1 LOAD %s %s", a, b);
    drain();
    send_line(sock, line);
}

/* Every texture built, the files of the squares round the start still being made: what X-Plane
   waits for then (sq=). */
static int preparing_ground(const struct state *st) { return st->left == 0 && st->squares > 0; }

/* One line: the textures left, then the download rate, or once every photo they wait for is in
   (all of them being built: b= reaches n=), that instead of a rate of 0.0, which read as stuck
   while the count went down (the user's Shadow, 2026-10-11). Once none is left, the squares whose
   files are being made. */
static void show(const struct state *st) {
    char what[200], progress[120], rate[32], *dot;
    int photos_in = st->left > 0 && st->building >= st->left;
    int nights_only = st->night > 0 && st->night >= st->left; /* the photos built: the night left */
    put_number(rate, sizeof rate, st->mbs, 1); /* the download rate, "15.2" */
    if (jumping)
        snprintf(what, sizeof what, french ? "Saut vers %s : chargement de l'ortho" : "Jump to %s: loading the ortho",
                 st->where);
    else
        snprintf(what, sizeof what, french ? "Chargement de l'ortho autour de %s" : "Loading the ortho around %s",
                 st->where);
    if (french && preparing_ground(st)) {
        snprintf(progress, sizeof progress, "Préparation du sol : %d carré%s  -  %d s", st->squares,
                 st->squares > 1 ? "s" : "", st->secs);
    } else if (preparing_ground(st)) {
        snprintf(progress, sizeof progress, "Preparing the ground: %d square%s  -  %d s", st->squares,
                 st->squares > 1 ? "s" : "", st->secs);
    } else if (french && nights_only) {
        snprintf(progress, sizeof progress, "%d textures de nuit à construire  -  %d s", st->left,
                 st->secs);
    } else if (nights_only) {
        snprintf(progress, sizeof progress, "%d night textures to build  -  %d s", st->left,
                 st->secs);
    } else if (french) {
        if ((dot = strchr(rate, '.')) != NULL) *dot = ','; /* 15,2 Mo/s */
        snprintf(progress, sizeof progress, "%d textures à construire  -  %s%s  -  %d s", st->left,
                 photos_in ? "photos reçues, construction en cours" : rate, photos_in ? "" : " Mo/s",
                 st->secs);
    } else {
        snprintf(progress, sizeof progress, "%d textures to build  -  %s%s  -  %d s", st->left,
                 photos_in ? "every photo in, building" : rate, photos_in ? "" : " MB/s", st->secs);
    }
    live_panel_show(what, progress, st->permille / 1000.0);
}

/* X-Plane held until Live says go at (lat, lon): `why` is "aircraft" at a flight's start (the
   aircraft's position), "jump" at a jump's (its destination); `at` names the moment in Log.txt.
   1 once Live said go, 2 if it called a jump off (stay), 0 if X-Plane goes on without its word
   (no streamer, or it stopped). */
static int hold_at(const char *at, const char *why, double lat, double lon) {
    char line[128], a[32], b[32], u[32];
    struct state st = {-1, 0, 0, 0, 0.0, "", 0, 0};
    double start, answered = 0, t, utc;
    int told = 0, r;
    if (sock == NO_SOCKET) return 0;
    /* the date too: the streamer gives the photos its season (a start's, never in flight), and
       the UTC time, whether it is night there (the local time X-Plane saves is its zone's) */
    put_number(a, sizeof a, lat, 6), put_number(b, sizeof b, lon, 6);
    utc = utc_ref ? XPLMGetDataf(utc_ref) : -1.0;
    put_number(u, sizeof u, isfinite(utc) ? utc : -1.0, 0); /* -1: not known */
    snprintf(line, sizeof line, "LIVE1 HOLD %s %s %s day=%d utc=%s", a, b, why,
             day_ref ? XPLMGetDatai(day_ref) : -1, u);
    put_number(a, sizeof a, lat, 3), put_number(b, sizeof b, lon, 3);
    snprintf(st.where, sizeof st.where, "%s %s", a, b);
    start = now();
    holding = 1;
    for (;;) {
        double asked = now();
        live_panel_tick();
        if (sock == NO_SOCKET) break; /* the plugin disabled meanwhile (X-Plane quitting) */
        r = ask(line, ASK_EVERY_S, &st);
        t = now();
        if (r == 1 || r == 2) {
            if (told) {
                if (r == 1) say("the ortho is built after %.0f s: X-Plane goes on", t - start);
                live_panel_hide();
            }
            holding = 0;
            return r;
        }
        if (r == -2) { /* nothing listens: no streamer, or it stopped */
            if (answered > 0) say("the streamer stopped: X-Plane goes on");
            break;
        }
        if (r == 0) {
            answered = t;
            if (!told) {
                say("X-Plane waits at %s until the ortho around %s is built (%d %s to go)", at, st.where,
                    preparing_ground(&st) ? st.squares : st.left, preparing_ground(&st) ? "squares" : "textures");
                told = 1;
            }
            show(&st);
            if (t - asked < ASK_EVERY_S) pause_for(ASK_EVERY_S - (t - asked));
        }
        if (answered == 0 && t - start > NO_STREAMER_S) break;
        if (answered > 0 && t - answered > SILENT_S) {
            say("the streamer stopped answering: X-Plane goes on");
            break;
        }
    }
    live_panel_hide();
    holding = 0;
    return 0;
}

static void hold(const char *at) {
    double lat, lon;
    if (sock != NO_SOCKET && position(&lat, &lon)) hold_at(at, "aircraft", lat, lon);
}

/* The jump's move, in X-Plane's local coordinates: x east, y up, z south at their origin, which
   X-Plane moves as the aircraft goes. A destination far from it lies on the earth's curve, its
   north, east and up tilted: they are measured there, with XPLMWorldToLocal as X-Plane converts. */
typedef struct {
    double x, y, z;
} vec3;
struct axes {
    vec3 n, e, u; /* north, east, up */
};
#define DEG (3.14159265358979323846 / 180.0)

static vec3 v3(double x, double y, double z) {
    vec3 v;
    v.x = x, v.y = y, v.z = z;
    return v;
}
static vec3 plus(vec3 a, vec3 b) { return v3(a.x + b.x, a.y + b.y, a.z + b.z); }
static vec3 minus(vec3 a, vec3 b) { return v3(a.x - b.x, a.y - b.y, a.z - b.z); }
static vec3 times(vec3 a, double k) { return v3(a.x * k, a.y * k, a.z * k); }
static double dot(vec3 a, vec3 b) { return a.x * b.x + a.y * b.y + a.z * b.z; }
static vec3 cross(vec3 a, vec3 b) { return v3(a.y * b.z - a.z * b.y, a.z * b.x - a.x * b.z, a.x * b.y - a.y * b.x); }
static vec3 unit(vec3 a) {
    double n = sqrt(dot(a, a));
    return n > 0.0 ? times(a, 1.0 / n) : a;
}

static vec3 local_at(double lat, double lon, double ele) {
    vec3 p;
    XPLMWorldToLocal(lat, lon, ele, &p.x, &p.y, &p.z);
    return p;
}

static struct axes axes_at(double lat, double lon, double ele) {
    struct axes a;
    double d = lat > 89.0 ? -0.001 : 0.001; /* a step north, or south from near the pole */
    vec3 p = local_at(lat, lon, ele), north = times(minus(local_at(lat + d, lon, ele), p), d > 0 ? 1.0 : -1.0);
    a.u = unit(minus(local_at(lat, lon, ele + 100.0), p));
    a.n = unit(minus(north, times(a.u, dot(north, a.u))));
    a.e = cross(a.n, a.u);
    return a;
}

/* X-Plane's attitude (sim/flightmodel/position/q: w x y z, turning the aircraft's axes, forward
   right down, into north east down at the local origin) as those axes in local coordinates. */
static void axes_of_q(const float q[4], vec3 *fwd, vec3 *right, vec3 *down) {
    double w = q[0], x = q[1], y = q[2], z = q[3], n = sqrt(w * w + x * x + y * y + z * z), c[3][3];
    w /= n, x /= n, y /= n, z /= n;
    c[0][0] = w * w + x * x - y * y - z * z, c[0][1] = 2 * (x * y - w * z), c[0][2] = 2 * (x * z + w * y);
    c[1][0] = 2 * (x * y + w * z), c[1][1] = w * w - x * x + y * y - z * z, c[1][2] = 2 * (y * z - w * x);
    c[2][0] = 2 * (x * z - w * y), c[2][1] = 2 * (y * z + w * x), c[2][2] = w * w - x * x - y * y + z * z;
    /* column j: axis j in north east down; local x is east, y up, z south */
    *fwd = v3(c[1][0], -c[2][0], -c[0][0]);
    *right = v3(c[1][1], -c[2][1], -c[0][1]);
    *down = v3(c[1][2], -c[2][2], -c[0][2]);
}

/* ... and back: the axes as X-Plane's quaternion, and its heading, pitch and roll. */
static void q_of_axes(vec3 fwd, vec3 right, vec3 down, float q[4], double hpr[3]) {
    double c[3][3], tr, s, w, x, y, z;
    c[0][0] = -fwd.z, c[0][1] = -right.z, c[0][2] = -down.z; /* north */
    c[1][0] = fwd.x, c[1][1] = right.x, c[1][2] = down.x;    /* east */
    c[2][0] = -fwd.y, c[2][1] = -right.y, c[2][2] = -down.y; /* down */
    tr = c[0][0] + c[1][1] + c[2][2];
    if (tr > 0.0) {
        s = sqrt(tr + 1.0) * 2.0;
        w = s / 4.0, x = (c[2][1] - c[1][2]) / s, y = (c[0][2] - c[2][0]) / s, z = (c[1][0] - c[0][1]) / s;
    } else if (c[0][0] > c[1][1] && c[0][0] > c[2][2]) {
        s = sqrt(1.0 + c[0][0] - c[1][1] - c[2][2]) * 2.0;
        w = (c[2][1] - c[1][2]) / s, x = s / 4.0, y = (c[0][1] + c[1][0]) / s, z = (c[0][2] + c[2][0]) / s;
    } else if (c[1][1] > c[2][2]) {
        s = sqrt(1.0 + c[1][1] - c[0][0] - c[2][2]) * 2.0;
        w = (c[0][2] - c[2][0]) / s, x = (c[0][1] + c[1][0]) / s, y = s / 4.0, z = (c[1][2] + c[2][1]) / s;
    } else {
        s = sqrt(1.0 + c[2][2] - c[0][0] - c[1][1]) * 2.0;
        w = (c[1][0] - c[0][1]) / s, x = (c[0][2] + c[2][0]) / s, y = (c[1][2] + c[2][1]) / s, z = s / 4.0;
    }
    q[0] = (float)w, q[1] = (float)x, q[2] = (float)y, q[3] = (float)z;
    hpr[0] = fmod(atan2(c[1][0], c[0][0]) / DEG + 360.0, 360.0);
    hpr[1] = asin(fmax(-1.0, fmin(1.0, -c[2][0]))) / DEG;
    hpr[2] = atan2(c[2][1], c[2][2]) / DEG;
}

/* `v` as seen at `from` (its north, east and up parts), turned `turn` degrees about the up, set
   at `to` the same way. */
static vec3 carried(vec3 v, const struct axes *from, const struct axes *to, double turn) {
    double n = dot(v, from->n), e = dot(v, from->e), u = dot(v, from->u), c = cos(turn * DEG), s = sin(turn * DEG);
    return plus(plus(times(to->n, n * c - e * s), times(to->e, n * s + e * c)), times(to->u, u));
}

/* The aircraft at (lat, lon) at once, at its height, flying as it flew: its ground speed, vertical
   speed, pitch, bank and crab kept, its velocity and attitude turned from the track it flies to
   `track` (degrees true; the heading stands for the track below 1 m/s). 1 once moved, 0 with no
   position of X-Plane's to move from. */
static int move_to(double lat, double lon, double track) {
    double here_lat, here_lon, ele = XPLMGetDatad(ele_ref), hpr[3], ve, vn, flown;
    float q[4] = {1.0f, 0.0f, 0.0f, 0.0f};
    struct axes from, to;
    vec3 v, p, fwd, right, down;
    if (!position(&here_lat, &here_lon)) return 0; /* no position: nothing moved */
    from = axes_at(here_lat, here_lon, ele);
    to = axes_at(lat, lon, ele);
    p = local_at(lat, lon, ele);
    v = v3(XPLMGetDataf(vx_ref), XPLMGetDataf(vy_ref), XPLMGetDataf(vz_ref));
    if (XPLMGetDatavf(q_ref, q, 0, 4) < 4 || fabs(q[0]) + fabs(q[1]) + fabs(q[2]) + fabs(q[3]) < 0.5f) {
        double psi = XPLMGetDataf(psi_ref) * DEG / 2.0; /* no attitude said: level, on its heading */
        q[0] = (float)cos(psi), q[1] = 0.0f, q[2] = 0.0f, q[3] = (float)sin(psi);
    }
    axes_of_q(q, &fwd, &right, &down);
    ve = dot(v, from.e), vn = dot(v, from.n);
    flown = hypot(ve, vn) > 1.0 ? atan2(ve, vn) : atan2(dot(fwd, from.e), dot(fwd, from.n));
    v = carried(v, &from, &to, track - flown / DEG);
    fwd = carried(fwd, &from, &to, track - flown / DEG);
    right = carried(right, &from, &to, track - flown / DEG);
    down = carried(down, &from, &to, track - flown / DEG);
    q_of_axes(fwd, right, down, q, hpr);
    XPLMSetDatad(x_ref, p.x);
    XPLMSetDatad(y_ref, p.y);
    XPLMSetDatad(z_ref, p.z);
    XPLMSetDataf(vx_ref, (float)v.x);
    XPLMSetDataf(vy_ref, (float)v.y);
    XPLMSetDataf(vz_ref, (float)v.z);
    XPLMSetDatavf(q_ref, q, 0, 4);
    XPLMSetDataf(psi_ref, (float)hpr[0]);
    XPLMSetDataf(theta_ref, (float)hpr[1]);
    XPLMSetDataf(phi_ref, (float)hpr[2]);
    return 1;
}

/* Live's jump ("LIVE1 JUMP lat lon track [dir=POINT]"): X-Plane held for the destination as at a
   start, then the aircraft moved there on Live's go, and a DIRECT TO to POINT made in its FMS
   (direct_to_start); called off, or without Live's word, it stays. */
static void jump(double lat, double lon, double track, const char *point) {
    int r;
    dt_said[0] = 0, dt_at = -1; /* the last DIRECT TO's word, not this jump's; its keys stopped */
    jumping = 1;
    r = hold_at("the jump", "jump", lat, lon);
    jumping = 0;
    if (r == 1 && !move_to(lat, lon, track)) {
        say("no position from X-Plane: the aircraft stays where it was");
    } else if (r == 1) {
        say("the aircraft jumped to %.4f %.4f, on a track of %.0f", lat, lon, track);
        if (point[0]) direct_to_start(point);
    } else if (r == 2) {
        say("the jump is called off (%s): the aircraft stays where it was",
            strcmp(stay_why, "ground") == 0 ? "the ground there is too high for its height" : stay_why);
    } else {
        say("no word from Live: the aircraft stays where it was");
    }
}

static int flag(XPLMDataRef ref) { return ref != NULL && XPLMGetDatai(ref) != 0; }

/* An online network's client loaded and enabled: xPilot (VATSIM), swift (VATSIM, IVAO...). */
static int network_client(void) {
    static const char *signatures[] = {"org.vatsim.xpilot", "org.swift-project.xswiftbus"};
    size_t i;
    for (i = 0; i < sizeof signatures / sizeof *signatures; i++) {
        XPLMPluginID id = XPLMFindPluginBySignature(signatures[i]);
        if (id != XPLM_NO_PLUGIN_ID && XPLMIsPluginEnabled(id)) return 1;
    }
    return 0;
}

#define FRAME_GAP_S 5.0 /* longer between two frames: X-Plane loaded or was held, no stutter */
static double frame_last = 0.0, frame_max = 0.0; /* the longest frame of the second */
static int frames = 0;

/* Every frame (it returns -1): the time since the one before, the longest of each second kept for
   the ask, which tells the streamer: X-Plane's stutters, next to what Live was doing (a user saw
   some while Live built, 2026-09-28). */
static float every_frame(float since_call, float since_loop, int counter, void *refcon) {
    double t = now(), gap = frame_last > 0.0 ? t - frame_last : 0.0;
    (void)since_call;
    (void)since_loop;
    (void)counter;
    (void)refcon;
    frame_last = t;
    if (gap > 0.0 && gap < FRAME_GAP_S) {
        if (gap > frame_max) frame_max = gap;
        frames++;
    }
    direct_to_step(t);
    return -1.0f;
}

/* The Plugins menu's "OrthoStudio XP Live": the jumps the pilot may ask from X-Plane, as from
   Live's window, in its language; each greyed until Live's answer to an ask says it can be made
   ("LIVE1 MENU tod point minutes=47": the top of descent, the minutes within the plan's end), and
   again once Live has said nothing for MENU_QUIET_S. */
#define MENU_QUIET_S 3.0
static const struct {
    const char *want, *en, *fr; /* what the next ask says once clicked, its words */
    int tod;                    /* made where the plan has its top of descent ahead, else in flight */
} JUMPS[] = {
    {"tod", "Jump: 10 NM before top of descent", "Saut : 10 NM avant le TOD", 1},
    {"minutes:10", "Jump: 10 minutes ahead", "Saut : 10 minutes en avant", 0},
    {"minutes:30", "Jump: 30 minutes ahead", "Saut : 30 minutes en avant", 0},
    {"minutes:60", "Jump: 60 minutes ahead", "Saut : 60 minutes en avant", 0},
};
#define N_JUMPS ((int)(sizeof JUMPS / sizeof JUMPS[0]))
static XPLMMenuID jump_menu = NULL;
static int jump_item = -1;        /* its item in the Plugins menu */
static int menu_french = 0;       /* the language of its words */
static double menu_heard = 0.0;   /* Live's last word on it */
/* the last click: Live's word unheeded MENU_QUIET_S after it */
static double menu_clicked_at = -MENU_QUIET_S;
static char menu_want[16];        /* the jump clicked, for the next ask */

/* Which jumps Live says can be made now: the rest of its "LIVE1 MENU" line (" tod minutes=47":
   the minutes no further than the plan's end, " minutes" alone without one), or NULL for none;
   its words in Live's language. */
static void menu_set(const char *kinds) {
    const char *m = kinds ? strstr(kinds, " minutes") : NULL;
    double left = 1e9;
    int i, on;
    if (!jump_menu) return;
    if (m && m[8] == '=' && !get_number(m + 9, &left, NULL)) left = 0.0; /* unreadable: none */
    for (i = 0; i < N_JUMPS; i++) {
        on = JUMPS[i].tod ? kinds && strstr(kinds, " tod") != NULL
                          : m && atoi(JUMPS[i].want + 8) <= left; /* "minutes:30" */
        XPLMEnableMenuItem(jump_menu, i, on);
        if (menu_french != french) XPLMSetMenuItemName(jump_menu, i, french ? JUMPS[i].fr : JUMPS[i].en, 0);
    }
    menu_french = french;
}

/* A jump clicked: said in the next ask, the menu greyed until Live's word on it after
   MENU_QUIET_S (a second click meanwhile would ask a second jump; an answer to an ask before the
   click may come late). */
static void menu_clicked(void *menu_ref, void *item_ref) {
    int i = (int)(intptr_t)item_ref;
    (void)menu_ref;
    if (i < 0 || i >= N_JUMPS) return;
    snprintf(menu_want, sizeof menu_want, "%s", JUMPS[i].want);
    menu_clicked_at = now();
    menu_set(NULL);
}

static void menu_open(void) {
    XPLMMenuID plugins = XPLMFindPluginsMenu();
    int i;
    if (!plugins) return;
    jump_item = XPLMAppendMenuItem(plugins, "OrthoStudio XP Live", NULL, 0);
    if (jump_item < 0) return;
    jump_menu = XPLMCreateMenu("OrthoStudio XP Live", plugins, jump_item, menu_clicked, NULL);
    if (!jump_menu) { /* its item taken out again: no menu, the jumps from Live's window alone */
        XPLMRemoveMenuItem(plugins, jump_item);
        return;
    }
    for (i = 0; i < N_JUMPS; i++) {
        XPLMAppendMenuItem(jump_menu, JUMPS[i].en, (void *)(intptr_t)i, 0);
        XPLMEnableMenuItem(jump_menu, i, 0);
    }
    menu_french = 0;
}

static void menu_close(void) {
    if (!jump_menu) return;
    XPLMDestroyMenu(jump_menu);
    XPLMRemoveMenuItem(XPLMFindPluginsMenu(), jump_item);
    jump_menu = NULL;
}

/* "LIVE1 JUMP lat lon track ...": 1 and its numbers for a place on the earth, 0 for anything else
   (a latitude past 90, a longitude past 180, no number or one cut short). */
static int jump_order(const char *buf, double *lat, double *lon, double *track) {
    const char *q = buf + 11;
    return strncmp(buf, "LIVE1 JUMP ", 11) == 0 && get_number(q, lat, &q) && *q == ' ' &&
           get_number(q + 1, lon, &q) && *q == ' ' && get_number(q + 1, track, &q) && (*q == ' ' || !*q) &&
           *lat >= -90.0 &&
           *lat <= 90.0 && *lon >= -180.0 && *lon <= 180.0;
}

/* Every second of a flight: whether the streamer has a notice ("LIVE1 NOTE id text"), and whether
   its cross was clicked; or a jump ("LIVE1 JUMP lat lon track [dir=POINT]"). The answers to the
   last ask are read without waiting. The ask says the second's frames, the longest in ms and how
   many, then what Live needs to know to jump, what came of the last DIRECT TO, and a jump clicked
   in the Plugins menu: "LIVE1 ASK max=123 n=45 jump=1 air=1 paused=0 replay=0 net=0 dirto=ok
   want=tod". Live's word on the menu ("LIVE1 MENU tod minutes") comes with each answer. */
static float every_second(float since_call, float since_loop, int counter, void *refcon) {
    char buf[256];
    long n;
    int id, at, jump_asked = 0, reads = 0;
    double jump_lat = 0.0, jump_lon = 0.0, jump_track = 0.0;
    char point[16] = "";
    (void)since_call;
    (void)since_loop;
    (void)counter;
    (void)refcon;
    if (sock == NO_SOCKET || flights == 0) return NOTE_EVERY_S;
    if (live_note_closed() && noted) closed_note = noted; /* its cross */
    while (reads++ < READS_AT_ONCE && (n = recv_now(sock, buf, sizeof buf - 1)) >= 0) {
        double la, lo, tr;
        buf[n] = 0;
        at = 0;
        language_of(buf);
        if (strncmp(buf, "LIVE1 NONE", 10) == 0) {
            noted = 0;
        } else if (sscanf(buf, "LIVE1 NOTE %d %n", &id, &at) == 1 && at > 0) {
            if (strncmp(buf + at, "lang=", 5) == 0 && strlen(buf + at) > 8) at += 8; /* "lang=fr " */
            if (id != noted && id != closed_note) say("%s", buf + at);
            noted = id;
            snprintf(note, sizeof note, "%s", buf + at);
            utf8_whole(note);
        } else if (jump_order(buf, &la, &lo, &tr)) {
            const char *dir = strstr(buf, " dir=");
            size_t k = 0;
            jump_lat = la, jump_lon = lo, jump_track = tr;
            jump_asked = 1;
            menu_want[0] = 0; /* a click meanwhile: one jump at a time */
            if (dir) /* a point's name: its letters and digits alone, which its keys type */
                for (dir += 5; k < sizeof point - 1 && ((*dir >= 'A' && *dir <= 'Z') || (*dir >= '0' && *dir <= '9'));)
                    point[k++] = *dir++;
            point[k] = 0;
        } else if (strncmp(buf, "LIVE1 MENU", 10) == 0) {
            /* unheeded while a click is unsaid or just after it: it may answer an older ask */
            if (!menu_want[0] && now() - menu_clicked_at > MENU_QUIET_S) menu_set(buf + 10);
            menu_heard = now();
        }
    }
    if (now() - menu_heard > MENU_QUIET_S) menu_set(NULL); /* Live gone, or one without MENU */
    if (noted && noted != closed_note)
        live_note_show(note, french);
    else
        live_note_hide();
    if (jump_asked) jump(jump_lat, jump_lon, jump_track, point);
    snprintf(buf, sizeof buf, "LIVE1 ASK max=%d n=%d jump=1 air=%d paused=%d replay=%d net=%d%s%s%s%s",
             (int)(frame_max * 1000.0 + 0.5), frames, ground_ref != NULL && !flag(ground_ref), flag(paused_ref),
             flag(replay_ref), network_client(), dt_said[0] ? " dirto=" : "", dt_said,
             menu_want[0] ? " want=" : "", menu_want);
    frame_max = 0.0;
    frames = 0;
    menu_want[0] = 0; /* said once: Live makes it, or refuses it */
    send_line(sock, buf);
    return NOTE_EVERY_S;
}

/* Whether a streamer listens on Live's port: only a refusal says no (nothing bound there). */
static int streamer_listens(void) {
    char buf[64];
    long n = 0;
    int no;
    live_socket s = open_socket();
    if (s == NO_SOCKET) return 1; /* cannot tell: everything stays as it is */
    send_line(s, "LIVE1 HELLO");
    if (wait_for(s, ALONE_S) > 0) n = recv_now(s, buf, sizeof buf);
    no = n < 0 && refused();
    close_socket(s);
    return !no;
}

/* Live's link in Custom Scenery taken out, never a folder: a symbolic link, or on Windows a
   junction (or a symbolic link where Developer Mode allows it), removed as a link, what it leads
   to untouched. 1 if it was there and went. */
#ifdef _WIN32
#define SEP "\\"
static int remove_link(const char *path) {
    wchar_t w[1300];
    WIN32_FIND_DATAW found;
    HANDLE h;
    if (!MultiByteToWideChar(CP_UTF8, 0, path, -1, w, (int)(sizeof w / sizeof *w))) return 0;
    h = FindFirstFileW(w, &found); /* the entry itself, not where it leads */
    if (h == INVALID_HANDLE_VALUE) return 0;
    FindClose(h);
    if (!(found.dwFileAttributes & FILE_ATTRIBUTE_REPARSE_POINT) ||
        !(found.dwFileAttributes & FILE_ATTRIBUTE_DIRECTORY))
        return 0;
    if (found.dwReserved0 != IO_REPARSE_TAG_MOUNT_POINT && found.dwReserved0 != IO_REPARSE_TAG_SYMLINK)
        return 0; /* another kind (a cloud file...): not Live's */
    return RemoveDirectoryW(w) != 0;
}
#else
#define SEP "/"
static int remove_link(const char *path) {
    struct stat st;
    return lstat(path, &st) == 0 && S_ISLNK(st.st_mode) && unlink(path) == 0;
}
#endif

/* A file by its UTF-8 name, for reading: Windows' own calls take UTF-16. */
static FILE *open_read(const char *path) {
#ifdef _WIN32
    wchar_t w[1300];
    if (!MultiByteToWideChar(CP_UTF8, 0, path, -1, w, (int)(sizeof w / sizeof *w))) return NULL;
    return _wfopen(w, L"rb");
#else
    return fopen(path, "rb");
#endif
}

/* Whether X-Plane's list has `name`'s line, and only unchecked ("SCENERY_PACK_DISABLED"): Live
   stopped as it should, its link kept so that X-Plane keeps the line where the pilot put it. */
static int listed_unchecked(const char *ini, const char *name) {
    char line[2048];
    int unchecked = 0, checked = 0;
    FILE *f = open_read(ini);
    if (!f) return 0;
    while (fgets(line, sizeof line, f)) {
        size_t n = strlen(line);
        const char *last;
        int off = strncmp(line, "SCENERY_PACK_DISABLED ", 22) == 0;
        if (!off && strncmp(line, "SCENERY_PACK ", 13) != 0) continue;
        while (n > 0 && strchr("\r\n \t/\\", line[n - 1])) line[--n] = 0;
        last = line + n;
        while (last > line && last[-1] != '/' && last[-1] != '\\' && last[-1] != ' ') last--;
        if (strcmp(last, name) != 0) continue;
        if (off)
            unchecked = 1;
        else
            checked = 1;
    }
    fclose(f);
    return unchecked && !checked;
}

/* Set at X-Plane's start when no streamer is there: Live cannot join this X-Plane, which lists
   its scenery once, and the plugin stays idle until X-Plane quits: no socket, no word in Log.txt,
   and Windows greys X-Plane as it always does when it stops responding. */
static int alone = 0;

/* Live's scenery in Custom Scenery while no streamer is there and its line is checked or gone:
   left behind (Live crashed, or left it installed and X-Plane started without it), or relisted by
   X-Plane itself, at the end and checked, after Live's folder was out of reach once. X-Plane lists
   its scenery after it starts its plugins (its Log.txt), so taken out now it is never read: Live
   makes the files its DSFs name only round the aircraft while it runs, and elsewhere X-Plane would
   find none (2026-09-30). Unchecked, the line stays with its link: Live stopped as it should, and
   X-Plane keeps the place the pilot gave it (2026-11-13). Only links Live made, never a folder;
   Live puts them back at its next start. */
static void take_out_if_alone(void) {
    static const char *links[] = {"z_osxp_live", "y_osxp_live_overlays", "y_osxp_live_lights"};
    char root[1024], path[1300], ini[1300];
    size_t i;
    if (streamer_listens()) return;
    alone = 1;
    root[0] = 0;
    XPLMGetSystemPath(root); /* with its separator at the end, in UTF-8 */
    if (!root[0]) return;
    snprintf(ini, sizeof ini, "%sCustom Scenery" SEP "scenery_packs.ini", root);
    for (i = 0; i < sizeof links / sizeof *links; i++) {
        if (listed_unchecked(ini, links[i])) continue;
        snprintf(path, sizeof path, "%sCustom Scenery" SEP "%s", root, links[i]);
        if (remove_link(path))
            say("Live is not running: its scenery %s is out of X-Plane until Live starts again", links[i]);
    }
}

/* A DIRECT TO in the aircraft's own FMS after a jump: direct_to.txt, which the streamer installs
   beside the plugin, says how for each aircraft family (its header). The first block whose "when"
   commands X-Plane has is read at the jump, its steps run a frame apart at least (direct_to_step,
   from every frame), keys pressed as the pilot would; nothing runs otherwise. */
#define DT_STEPS 48
#define DT_STEP_S 0.12  /* between two keys: the FMS's screen takes each */
#define DT_WHILE_MAX 20 /* a key pressed again while a screen line holds text, at most */
#define DT_WAIT_S 3.0   /* a text awaited this long by default */
#define DT_SECONDS_MAX 60.0 /* a wait or pause at most; more, below 0 or none: its default */
enum dt_kind { DT_PRESS, DT_PRESS_WHILE, DT_TYPE, DT_WAIT, DT_PAUSE };
struct dt_step {
    enum dt_kind kind;
    char name[96]; /* the command (press, type: its pattern), the screen line's dataref (wait) */
    char text[96]; /* the screen line (press while), the text awaited (wait) */
    double s;      /* seconds (wait, pause) */
};
static struct dt_step dt_steps[DT_STEPS];
static int dt_count = 0, dt_done = 0; /* its steps, the running one's count (dt_at, above) */
static double dt_next = 0.0, dt_until = 0.0;      /* the next key's time, a wait's end */
static char dt_point[16], dt_family[96];

static void press(const char *command) {
    XPLMCommandRef c = XPLMFindCommand(command);
    if (c) XPLMCommandOnce(c);
}

/* A screen line (a byte dataref) as text, spaces trimmed: "" for none. */
static const char *screen_line(const char *dataref, char *out, size_t size) {
    XPLMDataRef ref = XPLMFindDataRef(dataref);
    int n = ref ? XPLMGetDatab(ref, out, 0, (int)size - 1) : 0;
    char *start = out, *end;
    if (n > (int)size - 1) n = (int)size - 1; /* an aircraft's dataref may answer its whole size */
    out[n > 0 ? n : 0] = 0;
    while (*start == ' ') start++;
    end = start + strlen(start);
    while (end > start && end[-1] == ' ') *--end = 0;
    return start;
}

/* direct_to.txt's seconds at p, read as Live's numbers are (get_number); `otherwise` for none, one
   past DT_SECONDS_MAX or below 0. */
static double dt_seconds(const char *p, double otherwise) {
    double v;
    return get_number(p + strspn(p, " \t"), &v, NULL) && v >= 0.0 && v <= DT_SECONDS_MAX ? v : otherwise;
}

/* direct_to.txt's block for this aircraft into dt_steps: 1 if there is one. */
static int direct_to_load(void) {
    char root[1024], path[1300], line[256], word[16], a[96], b[96];
    int holds = 0, in_block = 0, found = 0, end = 0;
    FILE *f;
    root[0] = 0;
    XPLMGetSystemPath(root);
    snprintf(path, sizeof path, "%sResources" SEP "plugins" SEP "OrthoStudio XP Live" SEP "direct_to.txt", root);
    if (!root[0] || !(f = open_read(path))) return 0;
    dt_count = 0;
    while (!found && fgets(line, sizeof line, f)) {
        char *hash = strchr(line, '#'), *l;
        struct dt_step *s = &dt_steps[dt_count < DT_STEPS ? dt_count : DT_STEPS - 1];
        int n;
        if (hash) *hash = 0;
        l = line + strspn(line, " \t"); /* a line indented reads as one that is not */
        if (sscanf(l, "%15s", word) != 1) continue;
        if (strcmp(word, "aircraft") == 0) { /* a family: the one before, if it holds, is this aircraft's */
            if (in_block && holds && dt_count > 0) {
                found = 1;
                break;
            }
            in_block = holds = 1, dt_count = 0;
            hash = l + strlen("aircraft"); /* its name, after the word */
            snprintf(dt_family, sizeof dt_family, "%s", hash + strspn(hash, " \t"));
            dt_family[strcspn(dt_family, "\r\n")] = 0;
            continue;
        }
        if (!in_block) continue;
        if (strcmp(word, "when") == 0 && sscanf(l, "when %95s", a) == 1) {
            if (!XPLMFindCommand(a)) holds = 0;
            continue;
        }
        if (!holds || dt_count >= DT_STEPS) continue;
        memset(s, 0, sizeof *s);
        if (strcmp(word, "press") == 0 && (n = sscanf(l, "press %95s while %95s", a, b)) >= 1) {
            s->kind = n == 2 ? DT_PRESS_WHILE : DT_PRESS;
            snprintf(s->name, sizeof s->name, "%s", a);
            if (n == 2) snprintf(s->text, sizeof s->text, "%s", b);
        } else if (strcmp(word, "type") == 0 && sscanf(l, "type %95s", a) == 1 && strstr(a, "%c")) {
            s->kind = DT_TYPE;
            snprintf(s->name, sizeof s->name, "%s", a);
        } else if (strcmp(word, "wait") == 0 && sscanf(l, "wait %95s %95s%n", a, b, &end) == 2) {
            s->kind = DT_WAIT, s->s = dt_seconds(l + end, DT_WAIT_S);
            snprintf(s->name, sizeof s->name, "%s", a);
            snprintf(s->text, sizeof s->text, "%s", b);
        } else if (strcmp(word, "pause") == 0) {
            s->kind = DT_PAUSE, s->s = dt_seconds(l + 5, DT_STEP_S);
        } else {
            continue; /* a line it does not know: skipped */
        }
        dt_count++;
    }
    if (!found && in_block && holds && dt_count > 0) found = 1; /* the last block */
    fclose(f);
    if (!found) dt_count = 0;
    return found;
}

static void direct_to_start(const char *point) {
    snprintf(dt_point, sizeof dt_point, "%s", point);
    dt_at = -1, dt_said[0] = 0;
    if (!direct_to_load()) {
        snprintf(dt_said, sizeof dt_said, "none");
        say("no FMS of this aircraft in direct_to.txt: the DIRECT TO %s is the pilot's", point);
        return;
    }
    dt_at = 0, dt_done = 0, dt_next = now(), dt_until = 0.0;
}

static void direct_to_step(double t) {
    struct dt_step *s;
    char line[128], key[128];
    const char *pct, *shown;
    if (dt_at < 0 || t < dt_next) return;
    if (dt_at >= dt_count) {
        dt_at = -1;
        snprintf(dt_said, sizeof dt_said, "ok");
        say("DIRECT TO %s made in the FMS (%s)", dt_point, dt_family);
        return;
    }
    s = &dt_steps[dt_at];
    dt_next = t + DT_STEP_S;
    switch (s->kind) {
    case DT_PRESS:
        press(s->name);
        break;
    case DT_PRESS_WHILE:
        if (dt_done < DT_WHILE_MAX && screen_line(s->text, line, sizeof line)[0]) {
            press(s->name);
            dt_done++;
            return; /* this step again */
        }
        break;
    case DT_TYPE:
        if (dt_point[dt_done]) { /* the pattern with %c the next character */
            pct = strstr(s->name, "%c");
            snprintf(key, sizeof key, "%.*s%c%s", (int)(pct - s->name), s->name, dt_point[dt_done], pct + 2);
            press(key);
            dt_done++;
            return;
        }
        break;
    case DT_WAIT:
        if (dt_until <= 0.0) dt_until = t + s->s;
        shown = screen_line(s->name, line, sizeof line);
        if (!strstr(shown, s->text)) {
            if (t < dt_until) return;
            dt_at = -1;
            snprintf(dt_said, sizeof dt_said, "stopped");
            say("the DIRECT TO %s stopped: no %s on %s, which reads \"%s\"", dt_point, s->text, s->name, shown);
            return;
        }
        dt_until = 0.0;
        break;
    case DT_PAUSE:
        dt_next = t + s->s;
        break;
    }
    dt_at++, dt_done = 0;
}

PLUGIN_API int XPluginStart(char *outName, char *outSig, char *outDesc) {
    strcpy(outName, "OrthoStudio XP Live");
    strcpy(outSig, "orthostudio.live");
    strcpy(outDesc, "Makes X-Plane wait, while a flight loads or the aircraft jumps, until OrthoStudio XP Live has built the ortho there.");
    lat_ref = XPLMFindDataRef("sim/flightmodel/position/latitude");
    lon_ref = XPLMFindDataRef("sim/flightmodel/position/longitude");
    day_ref = XPLMFindDataRef("sim/time/local_date_days");
    utc_ref = XPLMFindDataRef("sim/time/zulu_time_sec");
    ground_ref = XPLMFindDataRef("sim/flightmodel/failures/onground_any");
    paused_ref = XPLMFindDataRef("sim/time/paused");
    replay_ref = XPLMFindDataRef("sim/time/is_in_replay");
    XPLMEnableFeature("XPLM_USE_NATIVE_PATHS", 1); /* X-Plane's folder as "/Users/...", on the Mac too */
    ele_ref = XPLMFindDataRef("sim/flightmodel/position/elevation");
    x_ref = XPLMFindDataRef("sim/flightmodel/position/local_x");
    y_ref = XPLMFindDataRef("sim/flightmodel/position/local_y");
    z_ref = XPLMFindDataRef("sim/flightmodel/position/local_z");
    vx_ref = XPLMFindDataRef("sim/flightmodel/position/local_vx");
    vy_ref = XPLMFindDataRef("sim/flightmodel/position/local_vy");
    vz_ref = XPLMFindDataRef("sim/flightmodel/position/local_vz");
    q_ref = XPLMFindDataRef("sim/flightmodel/position/q");
    psi_ref = XPLMFindDataRef("sim/flightmodel/position/psi");
    theta_ref = XPLMFindDataRef("sim/flightmodel/position/theta");
    phi_ref = XPLMFindDataRef("sim/flightmodel/position/phi");
#ifdef _WIN32
    {
        WSADATA wsa;
        winsock = WSAStartup(MAKEWORD(2, 2), &wsa) == 0;
    }
#endif
    take_out_if_alone();
#ifdef _WIN32
    if (!alone) DisableProcessWindowsGhosting(); /* paused by Live, X-Plane is not greyed nor offered to close */
#endif
    return 1;
}

PLUGIN_API void XPluginStop(void) {
    live_panels_close();
#ifdef _WIN32
    if (winsock) WSACleanup();
    winsock = 0;
#endif
}

PLUGIN_API int XPluginEnable(void) {
    if (!alone) { /* alone, no socket: every hold and ask returns at once */
        sock = open_socket();
        if (sock == NO_SOCKET) say("no UDP socket: X-Plane will not wait for the ortho");
    }
    XPLMRegisterFlightLoopCallback(every_second, NOTE_EVERY_S, NULL);
    XPLMRegisterFlightLoopCallback(every_frame, -1.0f, NULL);
    if (!alone) menu_open();
    return 1;
}

PLUGIN_API void XPluginDisable(void) {
    XPLMUnregisterFlightLoopCallback(every_second, NULL);
    XPLMUnregisterFlightLoopCallback(every_frame, NULL);
    menu_close();
    menu_want[0] = 0;
    live_note_hide();
    if (sock != NO_SOCKET) close_socket(sock);
    sock = NO_SOCKET;
}

PLUGIN_API void XPluginReceiveMessage(XPLMPluginID inFrom, int inMsg, void *inParam) {
    intptr_t param = (intptr_t)inParam;
    if (alone || inFrom != XPLM_PLUGIN_XPLANE) return; /* alone: not a word in Log.txt either */
    say("message %d (%ld)", inMsg, (long)param);
    if (holding) return; /* sent from within a hold (see `holding`): it holds already */
    if (inMsg == XPLM_MSG_PLANE_LOADED && param == 0) {
        flights++;
        tell_start();
    } else if (inMsg == XPLM_MSG_FMOD_BANK_LOADED && param == XPLM_RADIO_BANK)
        hold("the radio sounds");
    else if (inMsg == XPLM_MSG_LIVERY_LOADED && param == 0)
        hold("the livery");
}
