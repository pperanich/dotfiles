package peercred

import (
	"context"
	"net"
	"net/http"
	"os"
	"path/filepath"
	"testing"
)

type fakeBadConnListener struct {
	net.Listener
	sentBad bool
}

func (f *fakeBadConnListener) Accept() (net.Conn, error) {
	if !f.sentBad {
		f.sentBad = true
		c1, c2 := net.Pipe()
		_ = c2.Close()
		return c1, nil
	}
	return f.Listener.Accept()
}

func TestUnixPeerUIDAndAcceptResilience(t *testing.T) {
	dir, err := os.MkdirTemp("", "pc")
	if err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { _ = os.RemoveAll(dir) })
	sock := filepath.Join(dir, "t.s")
	rawLn, err := net.Listen("unix", sock)
	if err != nil {
		t.Fatalf("listen unix: %v", err)
	}
	// Inject a non-Unix conn before the real connection to verify Accept() drops it and keeps serving.
	ln := WrapListener(&fakeBadConnListener{Listener: rawLn})
	defer ln.Close()

	var gotUID uint32
	var gotOK bool
	srv := &http.Server{
		ConnContext: ConnContext,
		Handler: http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
			gotUID, gotOK = FromContext(r.Context())
			w.WriteHeader(http.StatusOK)
		}),
	}
	defer srv.Close()
	go func() { _ = srv.Serve(ln) }()

	client := &http.Client{
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				return (&net.Dialer{}).DialContext(ctx, "unix", sock)
			},
		},
	}
	resp, err := client.Get("http://unix/ping")
	if err != nil {
		t.Fatalf("GET unix: %v", err)
	}
	_ = resp.Body.Close()

	if !gotOK {
		t.Fatal("expected verified peer UID in request context")
	}
	if want := uint32(os.Getuid()); gotUID != want {
		t.Fatalf("got peer UID %d, want %d", gotUID, want)
	}
}
