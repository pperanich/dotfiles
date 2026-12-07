package main

import (
	"context"
	"crypto/tls"
	"errors"
	"flag"
	"fmt"
	"log"
	"net"
	"net/http"
	"os"
	"os/signal"
	"syscall"
	"time"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/api"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/config"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/forge"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/giteaproxy"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/mtls"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/peercred"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/store"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/web"
)

func main() {
	if err := run(); err != nil {
		log.Printf("git-token-brokerd: %v", err)
		os.Exit(1)
	}
}

func run() error {
	cfgPath := flag.String("config", "", "path to broker JSON configuration")
	flag.Parse()

	if *cfgPath == "" {
		return fmt.Errorf("-config is required")
	}
	cfg, err := config.Load(*cfgPath)
	if err != nil {
		return fmt.Errorf("load config: %w", err)
	}

	var (
		providers []forge.Provider
		giteaProv *forge.Gitea
	)
	if cfg.GitHub != nil && cfg.GitHub.Enabled {
		gh, err := forge.NewGitHub(*cfg.GitHub)
		if err != nil {
			return fmt.Errorf("init github provider: %w", err)
		}
		providers = append(providers, gh)
	}
	if cfg.Gitea != nil && cfg.Gitea.Enabled {
		gt, err := forge.NewGitea(*cfg.Gitea)
		if err != nil {
			return fmt.Errorf("init gitea provider: %w", err)
		}
		giteaProv = gt
		providers = append(providers, gt)
	}

	reg := forge.NewRegistry(providers...)
	st, err := store.New(cfg, reg)
	if err != nil {
		return fmt.Errorf("init store: %w", err)
	}

	ctx, stop := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stop()

	baseCtx := func(net.Listener) context.Context { return ctx }

	var (
		reqLn          net.Listener
		reqSrv         *http.Server
		webSrv         *http.Server
		webLn          net.Listener
		proxySrv       *http.Server
		remoteReqLn    net.Listener
		remoteReqSrv   *http.Server
		remoteProxyLn  net.Listener
		remoteProxySrv *http.Server
	)

	if cfg.RequestSocket != "" {
		reqLn, err = listenUnix(cfg.RequestSocket)
		if err != nil {
			return fmt.Errorf("listen request socket: %w", err)
		}
		defer os.Remove(cfg.RequestSocket)
		reqSrv = &http.Server{
			BaseContext:       baseCtx,
			ConnContext:       peercred.ConnContext,
			Handler:           api.NewRequesterHandler(cfg, st),
			ReadHeaderTimeout: 10 * time.Second,
		}
	}

	admLn, err := listenUnix(cfg.AdminSocket)
	if err != nil {
		return fmt.Errorf("listen admin socket: %w", err)
	}
	defer os.Remove(cfg.AdminSocket)
	admSrv := &http.Server{
		BaseContext:       baseCtx,
		ConnContext:       peercred.ConnContext,
		Handler:           api.NewAdminHandler(cfg, st),
		ReadHeaderTimeout: 10 * time.Second,
	}

	if cfg.WebSocket != "" {
		ui, err := web.New(cfg, st)
		if err != nil {
			return fmt.Errorf("init web ui: %w", err)
		}
		webLn, err = listenUnix(cfg.WebSocket)
		if err != nil {
			return fmt.Errorf("listen web socket: %w", err)
		}
		defer os.Remove(cfg.WebSocket)
		webSrv = &http.Server{
			BaseContext:       baseCtx,
			ConnContext:       peercred.ConnContext,
			Handler:           ui.Handler(),
			ReadHeaderTimeout: 10 * time.Second,
		}
	}

	if giteaProv != nil && cfg.Gitea.ProxyListen != "" {
		gp, err := giteaproxy.New(
			giteaProv.BaseURL(),
			cfg.GiteaProxyURL(),
			giteaProv.BotUsername(),
			giteaProv.BotPassword(),
			st.LookupProxyLease,
		)
		if err != nil {
			return fmt.Errorf("init gitea proxy: %w", err)
		}
		proxySrv = &http.Server{
			BaseContext:       baseCtx,
			Addr:              cfg.Gitea.ProxyListen,
			Handler:           gp,
			ReadHeaderTimeout: 15 * time.Second,
		}
	}

	if cfg.RemoteMTLS != nil && cfg.RemoteMTLS.Enabled {
		tlsCfg, err := mtls.ServerTLSConfig(cfg.RemoteMTLS.CAFile, cfg.RemoteMTLS.CertFile, cfg.RemoteMTLS.KeyFile)
		if err != nil {
			return fmt.Errorf("init remote mTLS: %w", err)
		}
		rawReqLn, err := net.Listen("tcp", cfg.RemoteMTLS.RequestListen)
		if err != nil {
			return fmt.Errorf("listen remote mTLS API %s: %w", cfg.RemoteMTLS.RequestListen, err)
		}
		remoteReqLn = tls.NewListener(rawReqLn, tlsCfg)
		remoteReqSrv = &http.Server{
			BaseContext:       baseCtx,
			Handler:           mtls.Middleware(cfg.RemoteMTLS.Principals, api.NewRequesterHandler(cfg, st)),
			ReadHeaderTimeout: 10 * time.Second,
		}

		if giteaProv != nil && cfg.RemoteMTLS.GiteaProxyListen != "" {
			rgp, err := giteaproxy.New(
				giteaProv.BaseURL(),
				cfg.RemoteGiteaProxyURL(),
				giteaProv.BotUsername(),
				giteaProv.BotPassword(),
				st.LookupProxyLease,
			)
			if err != nil {
				return fmt.Errorf("init remote gitea proxy: %w", err)
			}
			rgp.SetCallerFunc(func(r *http.Request) (string, bool) {
				c, ok := mtls.CallerFromContext(r.Context())
				return c.ID, ok
			})
			rawProxyLn, err := net.Listen("tcp", cfg.RemoteMTLS.GiteaProxyListen)
			if err != nil {
				_ = remoteReqLn.Close()
				return fmt.Errorf("listen remote mTLS Gitea proxy %s: %w", cfg.RemoteMTLS.GiteaProxyListen, err)
			}
			remoteProxyLn = tls.NewListener(rawProxyLn, tlsCfg)
			remoteProxySrv = &http.Server{
				BaseContext:       baseCtx,
				Handler:           mtls.Middleware(cfg.RemoteMTLS.Principals, rgp),
				ReadHeaderTimeout: 15 * time.Second,
			}
		}
	}

	errCh := make(chan error, 6)
	if reqSrv != nil {
		go serve("request-sock", reqSrv, peercred.WrapListener(reqLn), errCh)
	}
	go serve("admin-sock", admSrv, peercred.WrapListener(admLn), errCh)
	if webSrv != nil {
		go serve("web-sock", webSrv, peercred.WrapListener(webLn), errCh)
	}
	if proxySrv != nil {
		go func() {
			log.Printf("lease-enforcing Gitea proxy listening on %s", cfg.Gitea.ProxyListen)
			if err := proxySrv.ListenAndServe(); err != nil && !errors.Is(err, http.ErrServerClosed) {
				errCh <- fmt.Errorf("gitea-proxy: %w", err)
			}
		}()
	}
	if remoteReqSrv != nil {
		log.Printf("remote mTLS requester API listening on %s", cfg.RemoteMTLS.RequestListen)
		go serve("remote-mtls-api", remoteReqSrv, remoteReqLn, errCh)
	}
	if remoteProxySrv != nil {
		log.Printf("remote mTLS Gitea proxy listening on %s", cfg.RemoteMTLS.GiteaProxyListen)
		go serve("remote-mtls-gitea-proxy", remoteProxySrv, remoteProxyLn, errCh)
	}

	go func() {
		ticker := time.NewTicker(15 * time.Second)
		defer ticker.Stop()
		for {
			select {
			case <-ctx.Done():
				return
			case <-ticker.C:
				st.ReapExpired(ctx)
			}
		}
	}()

	var fatalErr error
	select {
	case <-ctx.Done():
		log.Println("shutting down git-token-brokerd and revoking active leases")
	case fatalErr = <-errCh:
		stop()
		log.Printf("fatal server error: %v", fatalErr)
	}

	// Cancel in-flight long-polls first, then shut down listeners, then revoke with a fresh context.
	st.CloseAllWaiters()

	shutdownCtx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	defer cancel()
	if reqSrv != nil {
		_ = reqSrv.Shutdown(shutdownCtx)
	}
	_ = admSrv.Shutdown(shutdownCtx)
	if webSrv != nil {
		_ = webSrv.Shutdown(shutdownCtx)
	}
	if proxySrv != nil {
		_ = proxySrv.Shutdown(shutdownCtx)
	}
	if remoteReqSrv != nil {
		_ = remoteReqSrv.Shutdown(shutdownCtx)
	}
	if remoteProxySrv != nil {
		_ = remoteProxySrv.Shutdown(shutdownCtx)
	}

	revokeCtx, revokeCancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer revokeCancel()
	st.RevokeAllActive(revokeCtx)

	return fatalErr
}

func listenUnix(path string) (net.Listener, error) {
	_ = os.Remove(path)
	ln, err := net.Listen("unix", path)
	if err != nil {
		return nil, err
	}
	// Access is confined by each socket's 0750 parent directory plus kernel LOCAL_PEERCRED checks.
	if err := os.Chmod(path, 0o666); err != nil {
		_ = ln.Close()
		return nil, fmt.Errorf("chmod %s: %w", path, err)
	}
	return ln, nil
}

func serve(name string, srv *http.Server, ln net.Listener, errCh chan<- error) {
	if err := srv.Serve(ln); err != nil && !errors.Is(err, http.ErrServerClosed) {
		errCh <- fmt.Errorf("%s: %w", name, err)
	}
}
