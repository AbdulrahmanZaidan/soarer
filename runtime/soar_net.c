/* Soarer runtime: networking (TCP, UDP, name resolution) over BSD sockets.
 *
 * Thin wrappers: a socket is its file descriptor (an int), every call that can fail
 * sets the Soarer error with the OS reason, and nothing is buffered here (the `net`
 * module adds line buffering in Soarer). With dead stripping, programs that do not
 * use `net` carry none of this. */
/* glibc declares dladdr, pthread_getattr_np, accept4 etc. only with _GNU_SOURCE */
#if defined(__linux__) && !defined(_GNU_SOURCE)
#define _GNU_SOURCE
#endif
#include "soar_rt.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#ifdef _WIN32
/* Winsock: the same calls, except that errors are in WSAGetLastError (the wrappers below
   copy them into errno), sockets close with closesocket, and option values are char *. */
#include "soar_win.h"
static _Thread_local int wsa_last;
static int wsa_errno(int e) {
    switch (e) {
    case WSAEWOULDBLOCK: return EAGAIN;
    case WSAEINPROGRESS: return EINPROGRESS;
    case WSAEINTR: return EINTR;
    case WSAETIMEDOUT: return EAGAIN;
    case WSAECONNREFUSED: return ECONNREFUSED;
    case WSAECONNRESET: return ECONNRESET;
    case WSAEADDRINUSE: return EADDRINUSE;
    default: return EIO;
    }
}
static int wsa_check(int r) {
    if (r == SOCKET_ERROR) {
        wsa_last = WSAGetLastError();
        errno = wsa_errno(wsa_last);
    }
    return r;
}
static int wsa_sock(SOCKET s) {
    if (s == INVALID_SOCKET) {
        wsa_last = WSAGetLastError();
        errno = wsa_errno(wsa_last);
        return -1;
    }
    return (int)s; /* socket handles fit in 32 bits */
}
#define socket(a, b, c) wsa_sock(socket(a, b, c))
#define accept(a, b, c) wsa_sock(accept(a, b, c))
#define connect(a, b, c) wsa_check(connect(a, b, (int)(c)))
#define bind(a, b, c) wsa_check(bind(a, b, (int)(c)))
#define listen(a, b) wsa_check(listen(a, b))
#define send(a, b, c, d) wsa_check(send(a, b, (int)(c), d))
#define recv(a, b, c, d) wsa_check(recv(a, b, (int)(c), d))
#define sendto(a, b, c, d, e, f) wsa_check(sendto(a, b, (int)(c), d, e, (int)(f)))
#define recvfrom(a, b, c, d, e, f) wsa_check(recvfrom(a, b, (int)(c), d, e, f))
#define setsockopt(a, b, c, d, e) wsa_check(setsockopt(a, b, c, (const char *)(d), (int)(e)))
#define getsockopt(a, b, c, d, e) wsa_check(getsockopt(a, b, c, (char *)(d), e))
#define poll(a, b, c) wsa_check(WSAPoll(a, b, c))
#define close(fd) closesocket(fd)
#define SHUT_WR SD_SEND
#else
#include <netdb.h>
#include <netinet/in.h>
#include <netinet/tcp.h>
#include <arpa/inet.h>
#include <poll.h>
#include <signal.h>
#include <sys/socket.h>
#include <sys/time.h>
#include <unistd.h>
#endif

static void net_error(const char *what, const char *detail) {
    char reason[300];
#ifdef _WIN32
    reason[0] = 0;
    if (errno == ETIMEDOUT) snprintf(reason, sizeof reason, "timed out");
    else FormatMessageA(FORMAT_MESSAGE_FROM_SYSTEM | FORMAT_MESSAGE_IGNORE_INSERTS, NULL, (DWORD)wsa_last, 0, reason,
                        sizeof reason, NULL);
    size_t rn = strlen(reason);
    while (rn && (reason[rn - 1] == '\n' || reason[rn - 1] == '\r' || reason[rn - 1] == '.')) reason[--rn] = 0;
    if (!rn) snprintf(reason, sizeof reason, "%s", strerror(errno));
#else
    snprintf(reason, sizeof reason, "%s", strerror(errno));
#endif
    char buf[600];
    if (detail && *detail)
        snprintf(buf, sizeof buf, "%s (%.200s): %s", what, detail, reason);
    else
        snprintf(buf, sizeof buf, "%s: %s", what, reason);
    soar_set_error(buf);
}

static void net_init(void) {
    static int done;
    if (!done) {
        done = 1;
#ifdef _WIN32
        WSADATA w;
        WSAStartup(MAKEWORD(2, 2), &w);
#else
        /* writing to a closed connection must fail with an error, not kill the program */
        signal(SIGPIPE, SIG_IGN);
#endif
    }
}

static struct addrinfo *resolve(SoarStr *host, int64_t port, int socktype, int passive) {
    struct addrinfo hints, *res = NULL;
    memset(&hints, 0, sizeof hints);
    hints.ai_family = AF_UNSPEC;
    hints.ai_socktype = socktype;
    if (passive) hints.ai_flags = AI_PASSIVE;
    char ps[16];
    snprintf(ps, sizeof ps, "%lld", (long long)port);
    const char *h = host && host->len ? host->data : NULL;
    int rc = getaddrinfo(h, ps, &hints, &res);
    if (rc != 0) {
        char buf[400];
        snprintf(buf, sizeof buf, "cannot resolve \"%.200s\": %s", h ? h : "", gai_strerror(rc));
        soar_set_error(buf);
        return NULL;
    }
    return res;
}

/* the addresses of a host name, as text */
SoarList *soar_net_resolve(SoarStr *host) {
    net_init();
    SoarList *l = soar_list_new(sizeof(void *), soar_drop_ptr_elem, 4);
    struct addrinfo *res = resolve(host, 0, SOCK_STREAM, 0);
    for (struct addrinfo *a = res; a; a = a->ai_next) {
        char txt[INET6_ADDRSTRLEN];
        void *src = a->ai_family == AF_INET ? (void *)&((struct sockaddr_in *)a->ai_addr)->sin_addr
                                            : (void *)&((struct sockaddr_in6 *)a->ai_addr)->sin6_addr;
        if (!inet_ntop(a->ai_family, src, txt, sizeof txt)) continue;
        int dup = 0;
        for (int64_t i = 0; i < l->len; i++)
            if (!strcmp(((SoarStr **)l->data)[i]->data, txt)) dup = 1;
        if (dup) continue;
        SoarStr *s = soar_str_from_cstr(txt);
        soar_list_push(l, &s);
    }
    if (res) freeaddrinfo(res);
    return l;
}

int64_t soar_tcp_connect(SoarStr *host, int64_t port, double timeout) {
    net_init();
    struct addrinfo *res = resolve(host, port, SOCK_STREAM, 0);
    if (!res) return -1;
    int fd = -1, err = 0;
    for (struct addrinfo *a = res; a; a = a->ai_next) {
        fd = socket(a->ai_family, a->ai_socktype, a->ai_protocol);
        if (fd < 0) { err = errno; continue; }
        if (timeout > 0) {
            /* non-blocking connect, then wait for it with poll */
#ifdef _WIN32
            u_long nb = 1;
            ioctlsocket(fd, FIONBIO, &nb);
            int rc = connect(fd, a->ai_addr, a->ai_addrlen);
            if (rc != 0 && (errno == EAGAIN || errno == EINPROGRESS)) {
#else
            int fl = fcntl(fd, F_GETFL, 0);
            fcntl(fd, F_SETFL, fl | O_NONBLOCK);
            int rc = connect(fd, a->ai_addr, a->ai_addrlen);
            if (rc != 0 && errno == EINPROGRESS) {
#endif
                struct pollfd p = { fd, POLLOUT, 0 };
                rc = poll(&p, 1, (int)(timeout * 1000));
                if (rc == 1) {
                    socklen_t len = sizeof err;
                    getsockopt(fd, SOL_SOCKET, SO_ERROR, &err, &len);
                    rc = err ? -1 : 0;
#ifdef _WIN32
                    if (err) { wsa_last = err; errno = wsa_errno(err); }
#else
                    if (err) errno = err;
#endif
                } else {
                    errno = rc == 0 ? ETIMEDOUT : errno;
                    rc = -1;
                }
            }
#ifdef _WIN32
            nb = 0;
            ioctlsocket(fd, FIONBIO, &nb);
#else
            fcntl(fd, F_SETFL, fl);
#endif
            if (rc == 0) break;
        } else if (connect(fd, a->ai_addr, a->ai_addrlen) == 0) {
            break;
        }
        err = errno;
        close(fd);
        fd = -1;
    }
    freeaddrinfo(res);
    if (fd < 0) {
        char d[300];
        snprintf(d, sizeof d, "%.200s:%lld", host->data, (long long)port);
        errno = err;
#ifdef _WIN32
        if (err != ETIMEDOUT) errno = wsa_errno(wsa_last);
#endif
        net_error("cannot connect", d);
        return -1;
    }
    int one = 1;
#ifdef SO_NOSIGPIPE
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one);
#endif
    (void)one;
    return fd;
}

int64_t soar_tcp_listen(SoarStr *host, int64_t port, int64_t backlog) {
    net_init();
    struct addrinfo *res = resolve(host, port, SOCK_STREAM, 1);
    if (!res) return -1;
    int fd = -1;
    for (struct addrinfo *a = res; a; a = a->ai_next) {
        fd = socket(a->ai_family, a->ai_socktype, a->ai_protocol);
        if (fd < 0) continue;
        int one = 1;
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
        if (bind(fd, a->ai_addr, a->ai_addrlen) == 0 && listen(fd, (int)(backlog > 0 ? backlog : 64)) == 0) break;
        close(fd);
        fd = -1;
    }
    freeaddrinfo(res);
    if (fd < 0) {
        char d[300];
        snprintf(d, sizeof d, "%.200s:%lld", host->len ? host->data : "*", (long long)port);
        net_error("cannot listen", d);
        return -1;
    }
    return fd;
}

/* the local port a socket is bound to (useful after listening on port 0) */
int64_t soar_sock_port(int64_t fd) {
    struct sockaddr_storage ss;
    socklen_t len = sizeof ss;
    if (getsockname((int)fd, (struct sockaddr *)&ss, &len) != 0) {
        net_error("cannot read the socket address", NULL);
        return -1;
    }
    if (ss.ss_family == AF_INET) return ntohs(((struct sockaddr_in *)&ss)->sin_port);
    return ntohs(((struct sockaddr_in6 *)&ss)->sin6_port);
}

static SoarStr *addr_text(struct sockaddr_storage *ss) {
    char txt[INET6_ADDRSTRLEN + 8], ip[INET6_ADDRSTRLEN] = "?";
    int port = 0;
    if (ss->ss_family == AF_INET) {
        inet_ntop(AF_INET, &((struct sockaddr_in *)ss)->sin_addr, ip, sizeof ip);
        port = ntohs(((struct sockaddr_in *)ss)->sin_port);
        snprintf(txt, sizeof txt, "%s:%d", ip, port);
    } else {
        inet_ntop(AF_INET6, &((struct sockaddr_in6 *)ss)->sin6_addr, ip, sizeof ip);
        port = ntohs(((struct sockaddr_in6 *)ss)->sin6_port);
        snprintf(txt, sizeof txt, "[%s]:%d", ip, port);
    }
    return soar_str_from_cstr(txt);
}

int64_t soar_tcp_accept(int64_t lfd) {
    int fd;
    do fd = accept((int)lfd, NULL, NULL);
    while (fd < 0 && errno == EINTR);
    if (fd < 0) {
        net_error("accept failed", NULL);
        return -1;
    }
#ifdef SO_NOSIGPIPE
    int one = 1;
    setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one);
#endif
    return fd;
}

SoarStr *soar_sock_peer(int64_t fd) {
    struct sockaddr_storage ss;
    socklen_t len = sizeof ss;
    if (getpeername((int)fd, (struct sockaddr *)&ss, &len) != 0) return soar_str_from_cstr("");
    return addr_text(&ss);
}

/* send all of `data`; returns the number of bytes sent */
int64_t soar_sock_send(int64_t fd, SoarStr *data) {
    int64_t off = 0;
    while (off < data->len) {
        ssize_t n = send((int)fd, data->data + off, (size_t)(data->len - off), 0);
        if (n < 0) {
            if (errno == EINTR) continue;
            net_error(errno == EAGAIN ? "send timed out" : "send failed", NULL);
            return off;
        }
        off += n;
    }
    return off;
}

/* up to `max` bytes; "" when the other side has closed the connection */
SoarStr *soar_sock_recv(int64_t fd, int64_t max) {
    char stackbuf[16384];
    if (max <= 0) max = sizeof stackbuf;
    char *buf = max <= (int64_t)sizeof stackbuf ? stackbuf : (char *)malloc((size_t)max);
    ssize_t n;
    do n = recv((int)fd, buf, (size_t)max, 0);
    while (n < 0 && errno == EINTR);
    SoarStr *s;
    if (n < 0) {
        net_error(errno == EAGAIN || errno == EWOULDBLOCK ? "receive timed out" : "receive failed", NULL);
        s = soar_str_new("", 0);
    } else {
        s = soar_str_new(buf, (int64_t)n);
    }
    if (buf != stackbuf) free(buf);
    return s;
}

/* whether data (or a closed connection) can be read within `timeout` seconds */
bool soar_sock_ready(int64_t fd, double timeout) {
    struct pollfd p = { (int)fd, POLLIN, 0 };
    int rc;
    do rc = poll(&p, 1, timeout < 0 ? -1 : (int)(timeout * 1000));
    while (rc < 0 && errno == EINTR);
    return rc > 0;
}

void soar_sock_set_timeout(int64_t fd, double seconds) {
#ifdef _WIN32
    DWORD ms = (DWORD)(seconds * 1000);
    setsockopt((SOCKET)fd, SOL_SOCKET, SO_RCVTIMEO, &ms, sizeof ms);
    setsockopt((SOCKET)fd, SOL_SOCKET, SO_SNDTIMEO, &ms, sizeof ms);
#else
    struct timeval tv;
    tv.tv_sec = (time_t)seconds;
    tv.tv_usec = (suseconds_t)((seconds - (double)tv.tv_sec) * 1e6);
    setsockopt((int)fd, SOL_SOCKET, SO_RCVTIMEO, &tv, sizeof tv);
    setsockopt((int)fd, SOL_SOCKET, SO_SNDTIMEO, &tv, sizeof tv);
#endif
}

/* disable Nagle's algorithm: small messages go out immediately (games, RPC) */
void soar_sock_set_nodelay(int64_t fd, bool on) {
    int v = on ? 1 : 0;
    setsockopt((int)fd, IPPROTO_TCP, TCP_NODELAY, &v, sizeof v);
}

void soar_sock_shutdown_write(int64_t fd) { shutdown((int)fd, SHUT_WR); }

void soar_sock_close(int64_t fd) {
    if (fd >= 0) close((int)fd);
}

/* ------------------------------------------------------------------ UDP */
int64_t soar_udp_open(SoarStr *host, int64_t port) {
    net_init();
    struct addrinfo *res = resolve(host, port, SOCK_DGRAM, 1);
    if (!res) return -1;
    int fd = -1;
    for (struct addrinfo *a = res; a; a = a->ai_next) {
        fd = socket(a->ai_family, a->ai_socktype, a->ai_protocol);
        if (fd < 0) continue;
        int one = 1;
        setsockopt(fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof one);
        if (bind(fd, a->ai_addr, a->ai_addrlen) == 0) break;
        close(fd);
        fd = -1;
    }
    freeaddrinfo(res);
    if (fd < 0) {
        char d[300];
        snprintf(d, sizeof d, "%.200s:%lld", host->len ? host->data : "*", (long long)port);
        net_error("cannot open UDP socket", d);
    }
    return fd;
}

int64_t soar_udp_send_to(int64_t fd, SoarStr *host, int64_t port, SoarStr *data) {
    struct sockaddr_storage local;
    socklen_t ll = sizeof local;
    int family = AF_UNSPEC;
    if (getsockname((int)fd, (struct sockaddr *)&local, &ll) == 0) family = local.ss_family;
    struct addrinfo hints, *res = NULL;
    memset(&hints, 0, sizeof hints);
    hints.ai_family = family;
    hints.ai_socktype = SOCK_DGRAM;
    char ps[16];
    snprintf(ps, sizeof ps, "%lld", (long long)port);
    int rc = getaddrinfo(host->data, ps, &hints, &res);
    if (rc != 0) {
        char buf[400];
        snprintf(buf, sizeof buf, "cannot resolve \"%.200s\": %s", host->data, gai_strerror(rc));
        soar_set_error(buf);
        return -1;
    }
    ssize_t n = sendto((int)fd, data->data, (size_t)data->len, 0, res->ai_addr, res->ai_addrlen);
    freeaddrinfo(res);
    if (n < 0) {
        net_error("UDP send failed", NULL);
        return -1;
    }
    return n;
}

/* one datagram (up to `max` bytes); the sender's "address:port" is written to *from */
SoarStr *soar_udp_recv_from(int64_t fd, int64_t max, SoarStr **from) {
    char stackbuf[2048];
    if (max <= 0) max = 65536;
    char *buf = max <= (int64_t)sizeof stackbuf ? stackbuf : (char *)malloc((size_t)max);
    struct sockaddr_storage ss;
    socklen_t len = sizeof ss;
    ssize_t n;
    do n = recvfrom((int)fd, buf, (size_t)max, 0, (struct sockaddr *)&ss, &len);
    while (n < 0 && errno == EINTR);
    SoarStr *s;
    if (n < 0) {
        net_error(errno == EAGAIN || errno == EWOULDBLOCK ? "receive timed out" : "UDP receive failed", NULL);
        s = soar_str_new("", 0);
        if (from) { soar_release(*from); *from = soar_str_new("", 0); }
    } else {
        s = soar_str_new(buf, (int64_t)n);
        if (from) { soar_release(*from); *from = addr_text(&ss); }
    }
    if (buf != stackbuf) free(buf);
    return s;
}
