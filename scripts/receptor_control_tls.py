#!/usr/bin/env python3
"""Mutual-TLS front for a Receptor control socket.

    receptor_control_tls.py --port 27198 --cert C --key K --cafile CA --socket /var/run/receptor/receptor.sock

Why not Receptor's own TCP control listener: Receptor requires every command arriving
on a non-Unix connection about signed remote work (results, cancel, release) to carry
its own signature, which receptorctl cannot produce (pkg/workceptor/controlsvc.go,
processSignature). Behind this proxy the commands reach Receptor over its Unix socket.

Why not socat: receptorctl ends a work payload with a bare TCP half-close and no TLS
close_notify (socket_interface.shutdown_write). Go's TLS accepts that; OpenSSL in socat
aborts the connection. Here the half-close is passed on to the Unix socket and the
response is still relayed back.

Clients must present a certificate issued by --cafile. TLS 1.3 only.
"""

import argparse
import logging
import socket
import ssl
import threading

log = logging.getLogger("receptor-control-tls")
BUF = 65536


def _pump_client_to_unix(tls_sock, unix_sock):
    try:
        while True:
            data = tls_sock.recv(BUF)
            if not data:  # close_notify, or receptorctl's bare half-close
                break
            unix_sock.sendall(data)
    except (ssl.SSLError, OSError):
        pass
    finally:
        try:
            unix_sock.shutdown(socket.SHUT_WR)
        except OSError:
            pass


def _handle(conn, addr, ctx, socket_path):
    try:
        tls_sock = ctx.wrap_socket(conn, server_side=True)
    except (ssl.SSLError, OSError) as e:
        log.warning("TLS handshake with %s failed: %s", addr[0], e)
        conn.close()
        return
    peer = dict(x[0] for x in tls_sock.getpeercert().get("subject", ()))
    log.info("connection from %s (%s)", addr[0], peer.get("commonName", "?"))
    unix_sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    try:
        unix_sock.connect(socket_path)
        writer = threading.Thread(target=_pump_client_to_unix, args=(tls_sock, unix_sock), daemon=True)
        writer.start()
        while True:
            data = unix_sock.recv(BUF)
            if not data:
                break
            tls_sock.sendall(data)
        # End the stream with a TLS close_notify. Dropping the TCP connection instead
        # makes receptorctl's last read fail (BrokenPipeError) and `work results` exit 1
        # although every byte arrived.
        try:
            tls_sock.settimeout(2)
            tls_sock.unwrap()
        except (ssl.SSLError, OSError):
            pass
        writer.join(timeout=5)
    except OSError as e:
        log.warning("connection from %s: %s", addr[0], e)
    finally:
        for s in (unix_sock, tls_sock):
            try:
                s.close()
            except OSError:
                pass


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--port", type=int, required=True)
    p.add_argument("--cert", required=True)
    p.add_argument("--key", required=True)
    p.add_argument("--cafile", required=True)
    p.add_argument("--socket", required=True)
    args = p.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")

    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.verify_mode = ssl.CERT_REQUIRED
    ctx.load_cert_chain(args.cert, args.key)
    ctx.load_verify_locations(args.cafile)
    ctx.options |= getattr(ssl, "OP_IGNORE_UNEXPECTED_EOF", 0)

    if socket.has_dualstack_ipv6():
        srv = socket.create_server(("", args.port), family=socket.AF_INET6, dualstack_ipv6=True)
    else:
        srv = socket.create_server(("0.0.0.0", args.port))
    log.info("listening on %d, forwarding to %s", args.port, args.socket)
    while True:
        conn, addr = srv.accept()
        threading.Thread(target=_handle, args=(conn, addr, ctx, args.socket), daemon=True).start()


if __name__ == "__main__":
    main()
