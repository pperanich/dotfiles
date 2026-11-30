package peercred

import (
	"context"
	"log"
	"net"
)

type ctxKey struct{}

// CredConn wraps a Unix domain connection with its kernel-verified peer UID.
type CredConn struct {
	net.Conn
	PeerUID uint32
}

// Listener accepts Unix connections and attaches kernel-verified peer UIDs.
type Listener struct {
	net.Listener
}

func WrapListener(ln net.Listener) *Listener {
	return &Listener{Listener: ln}
}

func (l *Listener) Accept() (net.Conn, error) {
	for {
		conn, err := l.Listener.Accept()
		if err != nil {
			return nil, err
		}
		uc, ok := conn.(*net.UnixConn)
		if !ok {
			log.Printf("peercred: closing unexpected non-unix connection %T", conn)
			_ = conn.Close()
			continue
		}
		uid, err := peerUID(uc)
		if err != nil {
			// Per-connection errors (e.g. client disconnected before getsockopt) must not kill Accept().
			log.Printf("peercred: dropping connection after peer lookup error: %v", err)
			_ = conn.Close()
			continue
		}
		return &CredConn{Conn: conn, PeerUID: uid}, nil
	}
}

// ConnContext attaches the verified peer UID to the HTTP server connection context.
func ConnContext(ctx context.Context, c net.Conn) context.Context {
	if cc, ok := c.(*CredConn); ok {
		return context.WithValue(ctx, ctxKey{}, cc.PeerUID)
	}
	return ctx
}

// WithUIDForTest injects a peer UID into ctx for unit tests that bypass net.Listener.
func WithUIDForTest(ctx context.Context, uid uint32) context.Context {
	return context.WithValue(ctx, ctxKey{}, uid)
}

// FromContext extracts the verified peer UID from an HTTP request context.
func FromContext(ctx context.Context) (uint32, bool) {
	uid, ok := ctx.Value(ctxKey{}).(uint32)
	return uid, ok
}
