/*
 * wingman-x11mirror: DWM-style live window thumbnails for Wingman under
 * Wine/Proton.
 *
 * Wine does not implement DwmRegisterThumbnail, so under Proton Wingman's
 * previews would be blank. Under Wine every top-level HWND is backed by an
 * X11 window (published by winex11 as the `__wine_x11_whole_window`
 * property), so Wingman resolves both the EVE client and its own preview
 * window to X11 ids and asks this helper to do what DWM would have done:
 *
 *   - redirect the source window (XComposite) and name its pixmap,
 *   - create a child window inside the preview window at the thumbnail
 *     rectangle, with an empty input shape so clicks reach Wingman,
 *   - scale the source (or a crop of it) into that child with XRender,
 *   - redraw whenever the source reports damage (XDamage).
 *
 * The helper never moves, resizes, restacks or sends input to a source
 * window. Redirecting a window does not change its geometry.
 *
 * Protocol: one TCP connection per Wingman process on 127.0.0.1, one
 * command per line, whitespace-separated integers:
 *
 *   HELLO <version>                    -> replies "OK wingman-x11mirror 1"
 *   REG <id> <dest-xid> <src-xid>      register or re-target thumbnail <id>
 *   UPD <id> <visible> <opacity> <dx> <dy> <dw> <dh>
 *       <has-src> <sx> <sy> <sw> <sh>
 *       <client-only> <cox> <coy> <cw> <ch>
 *   DEL <id>                           unregister
 *
 * Thumbnail ids are scoped to the connection; closing the connection
 * releases every thumbnail it owned, so a crashed Wingman leaves nothing
 * behind.
 *
 * Build: see Makefile in this directory.
 */

#define _GNU_SOURCE /* accept4 */

#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/Xcomposite.h>
#include <X11/extensions/Xdamage.h>
#include <X11/extensions/Xrender.h>
#include <X11/extensions/shape.h>

#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <netinet/in.h>
#include <poll.h>
#include <signal.h>
#include <stdarg.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/socket.h>
#include <unistd.h>

#define PROTOCOL_VERSION 1
#define DEFAULT_PORT 47123
#define MAX_CLIENTS 16
#define LINE_MAX_BYTES 512

static Display *dpy;
static int damage_event_base, damage_error_base;
static int verbose;

/* ---- logging ---------------------------------------------------------- */

static void logmsg(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    fputs("wingman-x11mirror: ", stderr);
    vfprintf(stderr, fmt, ap);
    fputc('\n', stderr);
    va_end(ap);
}

#define debug(...) do { if (verbose) logmsg(__VA_ARGS__); } while (0)

/* X errors are routine here: a source or preview window can be destroyed
 * by Wine at any moment, between our request and the server processing
 * it. Never exit on them. */
static int x_error_handler(Display *d, XErrorEvent *e)
{
    char text[128];
    XGetErrorText(d, e->error_code, text, sizeof text);
    debug("X error ignored: %s (request %d.%d, resource 0x%lx)", text,
          e->request_code, e->minor_code, e->resourceid);
    return 0;
}

/* ---- sources ---------------------------------------------------------- */

typedef struct Source {
    Window win;
    int refs;
    Damage damage;
    Pixmap pixmap;
    Picture picture;
    int w, h;
    int dirty;
    struct Source *next;
} Source;

static Source *sources;

static void source_drop_pixmap(Source *s)
{
    if (s->picture) XRenderFreePicture(dpy, s->picture);
    if (s->pixmap) XFreePixmap(dpy, s->pixmap);
    s->picture = 0;
    s->pixmap = 0;
}

/* Name the source's current backing pixmap. A pixmap is only valid for
 * one size of the window, so this runs again after every resize and map.
 * On failure the previous pixmap is kept: a frozen last frame is what DWM
 * shows for a minimized source, too. */
static void source_refresh(Source *s)
{
    XWindowAttributes wa;
    if (!XGetWindowAttributes(dpy, s->win, &wa)) return;
    if (wa.map_state != IsViewable) return;

    XSync(dpy, False);
    Pixmap px = XCompositeNameWindowPixmap(dpy, s->win);
    XRenderPictFormat *fmt = XRenderFindVisualFormat(dpy, wa.visual);
    if (!px || !fmt) return;
    Picture pic = XRenderCreatePicture(dpy, px, fmt, 0, NULL);
    XRenderSetPictureFilter(dpy, pic, FilterBilinear, NULL, 0);
    XSync(dpy, False);

    source_drop_pixmap(s);
    s->pixmap = px;
    s->picture = pic;
    s->w = wa.width;
    s->h = wa.height;
    s->dirty = 1;
    debug("source 0x%lx named %dx%d", s->win, s->w, s->h);
}

static Source *source_find(Window w)
{
    for (Source *s = sources; s; s = s->next)
        if (s->win == w) return s;
    return NULL;
}

static Source *source_acquire(Window w)
{
    Source *s = source_find(w);
    if (s) {
        s->refs++;
        return s;
    }
    s = calloc(1, sizeof *s);
    if (!s) return NULL;
    s->win = w;
    s->refs = 1;
    XSelectInput(dpy, w, StructureNotifyMask);
    XCompositeRedirectWindow(dpy, w, CompositeRedirectAutomatic);
    s->damage = XDamageCreate(dpy, w, XDamageReportNonEmpty);
    s->next = sources;
    sources = s;
    source_refresh(s);
    return s;
}

static void source_release(Source *s)
{
    if (!s || --s->refs > 0) return;
    for (Source **pp = &sources; *pp; pp = &(*pp)->next) {
        if (*pp == s) {
            *pp = s->next;
            break;
        }
    }
    source_drop_pixmap(s);
    if (s->damage) XDamageDestroy(dpy, s->damage);
    XCompositeUnredirectWindow(dpy, s->win, CompositeRedirectAutomatic);
    XSelectInput(dpy, s->win, NoEventMask);
    free(s);
}

/* ---- thumbnails ------------------------------------------------------- */

typedef struct Thumb {
    int client;            /* index into clients[] */
    unsigned long id;
    Window dest;
    Window child;
    Picture child_pic;
    Source *src;
    Window src_win;
    int visible, opacity;
    int dx, dy, dw, dh;
    int has_src, sx, sy, sw, sh;
    int client_only, cox, coy, cw, ch;
    int configured;
    struct Thumb *next;
} Thumb;

static Thumb *thumbs;

static Thumb *thumb_find(int client, unsigned long id)
{
    for (Thumb *t = thumbs; t; t = t->next)
        if (t->client == client && t->id == id) return t;
    return NULL;
}

static void thumb_destroy_child(Thumb *t)
{
    if (t->child_pic) XRenderFreePicture(dpy, t->child_pic);
    if (t->child) XDestroyWindow(dpy, t->child);
    t->child_pic = 0;
    t->child = 0;
}

static void thumb_free(Thumb *t)
{
    for (Thumb **pp = &thumbs; *pp; pp = &(*pp)->next) {
        if (*pp == t) {
            *pp = t->next;
            break;
        }
    }
    thumb_destroy_child(t);
    source_release(t->src);
    free(t);
}

static int thumb_ensure_child(Thumb *t)
{
    if (t->child) return 1;
    if (!t->dest || t->dw <= 0 || t->dh <= 0) return 0;

    XSetWindowAttributes a;
    memset(&a, 0, sizeof a);
    a.background_pixmap = None;
    a.border_pixel = 0;
    a.event_mask = ExposureMask | StructureNotifyMask;
    /* CopyFromParent depth and visual: the preview window may be a 32-bit
     * ARGB window (Wine's layered windows), and a child of another visual
     * would need its own colormap and would composite with garbage alpha. */
    t->child = XCreateWindow(dpy, t->dest, t->dx, t->dy, t->dw, t->dh, 0,
                             CopyFromParent, InputOutput, CopyFromParent,
                             CWBackPixmap | CWBorderPixel | CWEventMask, &a);
    if (!t->child) return 0;
    /* Empty input shape: every click, drag and wheel event passes through
     * to Wingman's own preview window underneath. */
    XShapeCombineRectangles(dpy, t->child, ShapeInput, 0, 0, NULL, 0,
                            ShapeSet, Unsorted);

    XWindowAttributes wa;
    XSync(dpy, False);
    if (!XGetWindowAttributes(dpy, t->child, &wa)) {
        t->child = 0;
        return 0;
    }
    XRenderPictFormat *fmt = XRenderFindVisualFormat(dpy, wa.visual);
    if (!fmt) {
        XDestroyWindow(dpy, t->child);
        t->child = 0;
        return 0;
    }
    t->child_pic = XRenderCreatePicture(dpy, t->child, fmt, 0, NULL);
    debug("thumb %lu: child 0x%lx in dest 0x%lx", t->id, t->child, t->dest);
    return 1;
}

static void thumb_draw(Thumb *t)
{
    if (!t->child || !t->child_pic || !t->visible) return;
    Source *s = t->src;
    if (!s || !s->picture || s->w <= 0 || s->h <= 0) return;

    /* The region of the source pixmap DWM would show. With
     * fSourceClientAreaOnly the Windows-side client rectangle is used,
     * unless the X window already is exactly the client area (the usual
     * case under Wine, where the WM draws any frame outside it). */
    int bx = 0, by = 0, bw = s->w, bh = s->h;
    if (t->client_only && t->cw > 0 && t->ch > 0 &&
        !(t->cw == s->w && t->ch == s->h)) {
        bx = t->cox;
        by = t->coy;
        bw = t->cw;
        bh = t->ch;
    }
    int rx = bx, ry = by, rw = bw, rh = bh;
    if (t->has_src) {
        rx = bx + t->sx;
        ry = by + t->sy;
        rw = t->sw;
        rh = t->sh;
    }
    if (rw <= 0 || rh <= 0 || t->dw <= 0 || t->dh <= 0) return;

    /* Destination pixel -> source pixel. DWM stretches to the destination
     * rectangle without preserving aspect; Wingman sizes its rectangles to
     * the aspect it wants, so do the same. */
    XTransform xf = {{
        {XDoubleToFixed((double)rw / t->dw), 0, XDoubleToFixed(rx)},
        {0, XDoubleToFixed((double)rh / t->dh), XDoubleToFixed(ry)},
        {0, 0, XDoubleToFixed(1.0)},
    }};
    XRenderSetPictureTransform(dpy, s->picture, &xf);

    Picture mask = None;
    if (t->opacity < 255) {
        XRenderColor c = {0, 0, 0, (unsigned short)(t->opacity * 257)};
        mask = XRenderCreateSolidFill(dpy, &c);
    }
    XRenderComposite(dpy, PictOpSrc, s->picture, mask, t->child_pic, 0, 0, 0,
                     0, 0, 0, (unsigned)t->dw, (unsigned)t->dh);
    if (mask) XRenderFreePicture(dpy, mask);
}

static void thumb_apply(Thumb *t)
{
    if (!t->configured) return;
    if (!thumb_ensure_child(t)) return;
    XMoveResizeWindow(dpy, t->child, t->dx, t->dy,
                      t->dw > 0 ? t->dw : 1, t->dh > 0 ? t->dh : 1);
    if (t->visible) {
        XMapRaised(dpy, t->child);
        thumb_draw(t);
    } else {
        XUnmapWindow(dpy, t->child);
    }
}

/* ---- commands --------------------------------------------------------- */

static void cmd_reg(int client, unsigned long id, Window dest, Window src)
{
    Thumb *t = thumb_find(client, id);
    if (!t) {
        t = calloc(1, sizeof *t);
        if (!t) return;
        t->client = client;
        t->id = id;
        t->visible = 1;
        t->opacity = 255;
        t->next = thumbs;
        thumbs = t;
    }
    if (t->dest != dest) {
        thumb_destroy_child(t);
        t->dest = dest;
    }
    if (t->src_win != src) {
        source_release(t->src);
        t->src = src ? source_acquire(src) : NULL;
        t->src_win = src;
    }
    debug("REG %lu dest=0x%lx src=0x%lx", id, dest, src);
    thumb_apply(t);
}

static void cmd_upd(int client, long *v)
{
    Thumb *t = thumb_find(client, (unsigned long)v[0]);
    if (!t) return;
    t->visible = v[1] != 0;
    t->opacity = v[2] < 0 ? 0 : v[2] > 255 ? 255 : (int)v[2];
    t->dx = (int)v[3];
    t->dy = (int)v[4];
    t->dw = (int)v[5];
    t->dh = (int)v[6];
    t->has_src = v[7] != 0;
    t->sx = (int)v[8];
    t->sy = (int)v[9];
    t->sw = (int)v[10];
    t->sh = (int)v[11];
    t->client_only = v[12] != 0;
    t->cox = (int)v[13];
    t->coy = (int)v[14];
    t->cw = (int)v[15];
    t->ch = (int)v[16];
    t->configured = 1;
    thumb_apply(t);
}

static void cmd_del(int client, unsigned long id)
{
    Thumb *t = thumb_find(client, id);
    if (t) thumb_free(t);
}

/* ---- network ---------------------------------------------------------- */

typedef struct Client {
    int fd;
    char buf[LINE_MAX_BYTES * 8];
    size_t len;
} Client;

static Client clients[MAX_CLIENTS];

static void client_close(int i)
{
    for (Thumb *t = thumbs, *next; t; t = next) {
        next = t->next;
        if (t->client == i) thumb_free(t);
    }
    close(clients[i].fd);
    clients[i].fd = -1;
    clients[i].len = 0;
    debug("client %d closed", i);
}

static void client_line(int i, char *line)
{
    char *save = NULL;
    char *verb = strtok_r(line, " \t\r", &save);
    if (!verb) return;
    long v[17];
    int n = 0;
    for (char *tok; n < 17 && (tok = strtok_r(NULL, " \t\r", &save)); n++)
        v[n] = strtol(tok, NULL, 0);

    if (!strcmp(verb, "HELLO")) {
        char reply[64];
        int len = snprintf(reply, sizeof reply, "OK wingman-x11mirror %d\n",
                           PROTOCOL_VERSION);
        if (write(clients[i].fd, reply, (size_t)len) < 0)
            debug("HELLO reply failed: %s", strerror(errno));
    } else if (!strcmp(verb, "REG") && n == 3) {
        cmd_reg(i, (unsigned long)v[0], (Window)v[1], (Window)v[2]);
    } else if (!strcmp(verb, "UPD") && n == 17) {
        cmd_upd(i, v);
    } else if (!strcmp(verb, "DEL") && n == 1) {
        cmd_del(i, (unsigned long)v[0]);
    } else {
        logmsg("ignoring malformed command '%s' (%d args)", verb, n);
    }
}

static void client_read(int i)
{
    Client *c = &clients[i];
    ssize_t r = read(c->fd, c->buf + c->len, sizeof c->buf - c->len - 1);
    if (r <= 0) {
        client_close(i);
        return;
    }
    c->len += (size_t)r;
    c->buf[c->len] = 0;
    char *start = c->buf, *nl;
    while ((nl = memchr(start, '\n', c->len - (size_t)(start - c->buf)))) {
        *nl = 0;
        client_line(i, start);
        if (c->fd < 0) return;
        start = nl + 1;
    }
    size_t rest = c->len - (size_t)(start - c->buf);
    if (rest >= sizeof c->buf - 1) {
        logmsg("client %d sent an over-long line; disconnecting", i);
        client_close(i);
        return;
    }
    memmove(c->buf, start, rest);
    c->len = rest;
}

static int listen_on(int port)
{
    int fd = socket(AF_INET, SOCK_STREAM | SOCK_CLOEXEC, 0);
    if (fd < 0) return -1;
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
    struct sockaddr_in addr;
    memset(&addr, 0, sizeof addr);
    addr.sin_family = AF_INET;
    addr.sin_port = htons((unsigned short)port);
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    if (bind(fd, (struct sockaddr *)&addr, sizeof addr) < 0 ||
        listen(fd, 4) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

/* ---- X events --------------------------------------------------------- */

static void handle_x_event(XEvent *ev)
{
    if (ev->type == damage_event_base + XDamageNotify) {
        XDamageNotifyEvent *de = (XDamageNotifyEvent *)ev;
        Source *s = source_find(de->drawable);
        XDamageSubtract(dpy, de->damage, None, None);
        if (s) s->dirty = 1;
        return;
    }
    switch (ev->type) {
    case ConfigureNotify: {
        Source *s = source_find(ev->xconfigure.window);
        if (s && (ev->xconfigure.width != s->w ||
                  ev->xconfigure.height != s->h))
            source_refresh(s);
        break;
    }
    case MapNotify: {
        Source *s = source_find(ev->xmap.window);
        if (s) source_refresh(s);
        break;
    }
    case DestroyNotify: {
        Source *s = source_find(ev->xdestroywindow.window);
        if (s) source_drop_pixmap(s);
        for (Thumb *t = thumbs; t; t = t->next) {
            if (t->child == ev->xdestroywindow.window) {
                /* The preview window went first; its children went with
                 * it. Forget them without touching the server. */
                t->child = 0;
                t->child_pic = 0;
                t->dest = 0;
            }
        }
        break;
    }
    case Expose:
        if (ev->xexpose.count == 0)
            for (Thumb *t = thumbs; t; t = t->next)
                if (t->child == ev->xexpose.window) thumb_draw(t);
        break;
    default:
        break;
    }
}

static void redraw_dirty(void)
{
    for (Thumb *t = thumbs; t; t = t->next)
        if (t->src && t->src->dirty) thumb_draw(t);
    for (Source *s = sources; s; s = s->next) s->dirty = 0;
}

/* ---- main ------------------------------------------------------------- */

static volatile sig_atomic_t stop;
static void on_signal(int sig) { (void)sig; stop = 1; }

int main(int argc, char **argv)
{
    int port = DEFAULT_PORT;
    const char *env_port = getenv("WINGMAN_X11MIRROR_PORT");
    if (env_port) port = atoi(env_port);
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "-v")) verbose = 1;
        else if (!strcmp(argv[i], "-p") && i + 1 < argc) port = atoi(argv[++i]);
        else {
            fprintf(stderr, "usage: %s [-v] [-p port]\n", argv[0]);
            return 2;
        }
    }

    dpy = XOpenDisplay(NULL);
    if (!dpy) {
        logmsg("cannot open X display (is DISPLAY set?)");
        return 1;
    }
    int ev_base, err_base, major = 0, minor = 2;
    if (!XCompositeQueryExtension(dpy, &ev_base, &err_base) ||
        !XCompositeQueryVersion(dpy, &major, &minor) ||
        (major == 0 && minor < 2)) {
        logmsg("X server lacks Composite >= 0.2");
        return 1;
    }
    if (!XDamageQueryExtension(dpy, &damage_event_base, &damage_error_base)) {
        logmsg("X server lacks DAMAGE");
        return 1;
    }
    if (!XRenderQueryExtension(dpy, &ev_base, &err_base)) {
        logmsg("X server lacks RENDER");
        return 1;
    }
    if (!XShapeQueryExtension(dpy, &ev_base, &err_base)) {
        logmsg("X server lacks SHAPE");
        return 1;
    }
    XSetErrorHandler(x_error_handler);

    int lfd = listen_on(port);
    if (lfd < 0) {
        logmsg("cannot listen on 127.0.0.1:%d: %s", port, strerror(errno));
        return 1;
    }
    for (int i = 0; i < MAX_CLIENTS; i++) clients[i].fd = -1;

    signal(SIGINT, on_signal);
    signal(SIGTERM, on_signal);
    signal(SIGPIPE, SIG_IGN);
    logmsg("listening on 127.0.0.1:%d", port);

    while (!stop) {
        struct pollfd pfd[MAX_CLIENTS + 2];
        int map[MAX_CLIENTS + 2];
        int n = 0;
        pfd[n].fd = ConnectionNumber(dpy);
        pfd[n].events = POLLIN;
        map[n++] = -2;
        pfd[n].fd = lfd;
        pfd[n].events = POLLIN;
        map[n++] = -1;
        for (int i = 0; i < MAX_CLIENTS; i++) {
            if (clients[i].fd < 0) continue;
            pfd[n].fd = clients[i].fd;
            pfd[n].events = POLLIN;
            map[n++] = i;
        }

        for (int k = 0; k < n; k++) pfd[k].revents = 0;
        XFlush(dpy);
        if (!XPending(dpy) && poll(pfd, (nfds_t)n, -1) < 0) {
            if (errno == EINTR) continue;
            logmsg("poll: %s", strerror(errno));
            break;
        }

        for (int k = 1; k < n; k++) {
            if (!(pfd[k].revents & (POLLIN | POLLHUP | POLLERR))) continue;
            if (map[k] == -1) {
                int cfd = accept4(lfd, NULL, NULL, SOCK_CLOEXEC);
                if (cfd < 0) continue;
                int slot = -1;
                for (int i = 0; i < MAX_CLIENTS; i++)
                    if (clients[i].fd < 0) { slot = i; break; }
                if (slot < 0) {
                    logmsg("too many clients; refusing one");
                    close(cfd);
                    continue;
                }
                clients[slot].fd = cfd;
                clients[slot].len = 0;
                debug("client %d connected", slot);
            } else if (clients[map[k]].fd >= 0) {
                client_read(map[k]);
            }
        }

        while (XPending(dpy)) {
            XEvent ev;
            XNextEvent(dpy, &ev);
            handle_x_event(&ev);
        }
        redraw_dirty();
    }

    for (int i = 0; i < MAX_CLIENTS; i++)
        if (clients[i].fd >= 0) client_close(i);
    XCloseDisplay(dpy);
    return 0;
}
