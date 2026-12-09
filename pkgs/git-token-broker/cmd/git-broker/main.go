package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net"
	"net/http"
	"net/url"
	"os"
	"os/exec"
	"os/signal"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unicode/utf8"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/mtls"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/store"
	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/web"
)

const (
	defaultRequestSocket = "/var/lib/git-token-broker/sockets/req/request.sock"
	defaultAdminSocket   = "/var/lib/git-token-broker/sockets/adm/admin.sock"
)

func main() {
	if len(os.Args) < 2 {
		usage()
		os.Exit(2)
	}
	cmd := os.Args[1]
	args := os.Args[2:]
	var err error
	switch cmd {
	case "request":
		err = cmdRequest(args, false)
	case "exec":
		err = cmdRequest(args, true)
	case "revoke":
		err = cmdRequesterRevoke(args)
	case "list":
		err = cmdList(args)
	case "show":
		err = cmdShow(args)
	case "approve":
		err = cmdApprove(args)
	case "reject":
		err = cmdReject(args)
	case "admin-revoke":
		err = cmdRevoke(args, adminSocket())
	case "hash-password":
		err = cmdHashPassword()
	case "-h", "--help", "help":
		usage()
		return
	default:
		fmt.Fprintf(os.Stderr, "git-broker: unknown subcommand %q\n", cmd)
		usage()
		os.Exit(2)
	}
	if err != nil {
		if errors.Is(err, flag.ErrHelp) {
			return
		}
		var exitErr *exec.ExitError
		if errors.As(err, &exitErr) {
			os.Exit(exitErr.ExitCode())
		}
		fmt.Fprintf(os.Stderr, "git-broker: %v\n", err)
		os.Exit(1)
	}
}

func usage() {
	fmt.Fprintln(os.Stderr, `usage:
  Requester (hermes):
    git-broker request --forge <github|gitea> --repo <owner/repo> --perm <k:v,...> [--ttl 15m] [--branch <name>] --reason <text> [--wait]
    git-broker exec    --forge <github|gitea> --repo <owner/repo> --perm <k:v,...> [--ttl 15m] [--branch <name>] --reason <text> -- <command...>
    git-broker revoke <id>

  Gitea API via exec:
    Exports GIT_BROKER_GITEA_PROXY_URL and GIT_BROKER_TOKEN. HTTP clients (e.g. curl) hitting
    the Gitea proxy must pass mTLS files GIT_BROKER_TLS_CA, GIT_BROKER_TLS_CERT, and
    GIT_BROKER_TLS_KEY plus header "Authorization: token $GIT_BROKER_TOKEN".

  Operator (admin):
    git-broker list
    git-broker show <id>
    git-broker approve <id> [--perm <k:v,...>] [--ttl 10m] [--note <text>]
    git-broker reject <id> --reason <text>
    git-broker admin-revoke <id>
    git-broker hash-password < password-file`)
}

func requestSocket() string {
	if s := os.Getenv("GIT_BROKER_REQUEST_SOCKET"); s != "" {
		return s
	}
	return defaultRequestSocket
}

func adminSocket() string {
	if s := os.Getenv("GIT_BROKER_ADMIN_SOCKET"); s != "" {
		return s
	}
	return defaultAdminSocket
}

type tlsFiles struct {
	ca   string
	cert string
	key  string
}

func requesterTransport(timeout time.Duration) (*http.Client, string, *tlsFiles, error) {
	rawURL := strings.TrimSpace(os.Getenv("GIT_BROKER_REQUEST_URL"))
	if rawURL == "" {
		return unixClient(requestSocket(), timeout), "http://unix", nil, nil
	}
	trimmed := strings.TrimRight(rawURL, "/")
	parsed, err := url.Parse(trimmed)
	if err != nil || parsed.Scheme != "https" || parsed.Host == "" {
		return nil, "", nil, fmt.Errorf("GIT_BROKER_REQUEST_URL must be an https:// URL")
	}
	tf := &tlsFiles{
		ca:   strings.TrimSpace(os.Getenv("GIT_BROKER_TLS_CA")),
		cert: strings.TrimSpace(os.Getenv("GIT_BROKER_TLS_CERT")),
		key:  strings.TrimSpace(os.Getenv("GIT_BROKER_TLS_KEY")),
	}
	if tf.ca == "" || tf.cert == "" || tf.key == "" {
		return nil, "", nil, fmt.Errorf("GIT_BROKER_REQUEST_URL requires GIT_BROKER_TLS_CA, GIT_BROKER_TLS_CERT, and GIT_BROKER_TLS_KEY")
	}
	tlsCfg, err := mtls.ClientTLSConfig(tf.ca, tf.cert, tf.key)
	if err != nil {
		return nil, "", nil, err
	}
	return &http.Client{
		Timeout: timeout,
		Transport: &http.Transport{
			TLSClientConfig: tlsCfg,
		},
	}, trimmed, tf, nil
}

func unixClient(sock string, timeout time.Duration) *http.Client {
	return &http.Client{
		Timeout: timeout,
		Transport: &http.Transport{
			DialContext: func(ctx context.Context, _, _ string) (net.Conn, error) {
				return (&net.Dialer{}).DialContext(ctx, "unix", sock)
			},
		},
	}
}

func parsePerms(raw string) (map[string]string, error) {
	out := map[string]string{}
	if strings.TrimSpace(raw) == "" {
		return out, nil
	}
	for _, part := range strings.Split(raw, ",") {
		kv := strings.SplitN(strings.TrimSpace(part), ":", 2)
		if len(kv) != 2 || kv[0] == "" || kv[1] == "" {
			return nil, fmt.Errorf("invalid permission %q (expected name:read|write)", part)
		}
		out[kv[0]] = kv[1]
	}
	return out, nil
}

func doJSON(client *http.Client, method, endpoint string, in any, out any) error {
	return doJSONContext(context.Background(), client, method, endpoint, in, out)
}

func doJSONContext(ctx context.Context, client *http.Client, method, endpoint string, in any, out any) error {
	var body io.Reader
	if in != nil {
		b, err := json.Marshal(in)
		if err != nil {
			return err
		}
		body = bytes.NewReader(b)
	}
	req, err := http.NewRequestWithContext(ctx, method, endpoint, body)
	if err != nil {
		return err
	}
	if in != nil {
		req.Header.Set("Content-Type", "application/json")
	}
	resp, err := client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	raw, err := io.ReadAll(io.LimitReader(resp.Body, 1<<20))
	if err != nil {
		return err
	}
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		var errObj struct {
			Error string `json:"error"`
		}
		if json.Unmarshal(raw, &errObj) == nil && errObj.Error != "" {
			return fmt.Errorf("%s (HTTP %d)", errObj.Error, resp.StatusCode)
		}
		return fmt.Errorf("HTTP %d: %s", resp.StatusCode, strings.TrimSpace(string(raw)))
	}
	if out != nil {
		return json.Unmarshal(raw, out)
	}
	return nil
}

func cmdRequest(args []string, runExec bool) error {
	fs := flag.NewFlagSet("request", flag.ContinueOnError)
	forgeName := fs.String("forge", "", "github or gitea")
	repo := fs.String("repo", "", "owner/repo")
	permStr := fs.String("perm", "contents:write", "comma-separated perm:level pairs")
	ttlStr := fs.String("ttl", "15m", "requested lease TTL")
	reason := fs.String("reason", "", "human-readable justification")
	branch := fs.String("branch", "", "optional branch hint")
	wait := fs.Bool("wait", runExec, "wait for human decision")
	waitTimeout := fs.Duration("wait-timeout", 15*time.Minute, "max total wait for approval")
	if err := fs.Parse(args); err != nil {
		return err
	}
	cmdArgs := fs.Args()
	if runExec && len(cmdArgs) == 0 {
		return fmt.Errorf("exec requires '-- <command...>'")
	}
	perms, err := parsePerms(*permStr)
	if err != nil {
		return err
	}
	ttl, err := time.ParseDuration(*ttlStr)
	if err != nil {
		return fmt.Errorf("invalid --ttl: %w", err)
	}

	client, apiBase, tf, err := requesterTransport(90 * time.Second)
	if err != nil {
		return err
	}
	var created struct {
		Request   store.Request `json:"request"`
		ReviewURL string        `json:"review_url"`
	}
	if err := doJSON(client, http.MethodPost, apiBase+"/v1/requests", map[string]any{
		"forge":       *forgeName,
		"repo":        *repo,
		"permissions": perms,
		"ttl_seconds": int(ttl.Seconds()),
		"reason":      *reason,
		"branch_hint": *branch,
	}, &created); err != nil {
		return err
	}

	if created.Request.Status == store.StatusPending {
		fmt.Fprintf(os.Stderr, "Request %s pending human approval: %s\n", created.Request.ID, created.ReviewURL)
	}
	if !*wait {
		return json.NewEncoder(os.Stdout).Encode(created)
	}

	waitCtx, stopWait := signal.NotifyContext(context.Background(), syscall.SIGINT, syscall.SIGTERM)
	defer stopWait()

	oscOut, closeOSC := openOSC7501Writer()
	defer closeOSC()
	oscActive := false
	clearOSC := func() {
		if oscActive && oscOut != nil {
			_, _ = io.WriteString(oscOut, formatOSC7501Clear(created.Request.ID))
			oscActive = false
		}
	}
	defer clearOSC()
	if created.Request.Status == store.StatusPending && oscOut != nil {
		_, _ = io.WriteString(oscOut, formatOSC7501Blocked(created.Request.ID, created.Request.Repo, created.ReviewURL))
		oscActive = true
	}

	deadline := time.Now().Add(*waitTimeout)
	baseURL := apiBase + "/v1/requests/" + url.PathEscape(created.Request.ID)
	firstWait := "30s"
	if created.Request.Status == store.StatusApproved {
		firstWait = "0s"
	}
	for {
		if waitCtx.Err() != nil {
			return fmt.Errorf("interrupted while waiting for approval on %s (%s)", created.Request.ID, created.ReviewURL)
		}
		if time.Now().After(deadline) {
			return fmt.Errorf("timed out waiting for approval on %s (%s)", created.Request.ID, created.ReviewURL)
		}
		reqURL := baseURL + "?wait=" + firstWait + "&redeem=1"
		firstWait = "30s"
		var res store.RedeemResult
		if err := doJSONContext(waitCtx, client, http.MethodGet, reqURL, nil, &res); err != nil {
			if waitCtx.Err() != nil {
				return fmt.Errorf("interrupted while waiting for approval on %s (%s)", created.Request.ID, created.ReviewURL)
			}
			return err
		}
		switch res.Request.Status {
		case store.StatusPending:
			continue
		case store.StatusRejected:
			return fmt.Errorf("request %s rejected: %s", res.Request.ID, res.Request.Feedback)
		case store.StatusExpired, store.StatusRevoked:
			return fmt.Errorf("request %s ended in status %s: %s", res.Request.ID, res.Request.Status, res.Request.Feedback)
		case store.StatusApproved:
			clearOSC()
			stopWait()
			if !runExec {
				return json.NewEncoder(os.Stdout).Encode(res)
			}
			if res.Token == "" {
				return fmt.Errorf("request %s token was already redeemed or unavailable", res.Request.ID)
			}
			return runWithToken(res, cmdArgs, tf)
		}
	}
}

func sanitizeOSCID(raw string) string {
	var b strings.Builder
	for i := 0; i < len(raw); i++ {
		c := raw[i]
		if (c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') || (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.' {
			b.WriteByte(c)
		}
	}
	if b.Len() == 0 {
		return "pending"
	}
	return b.String()
}

func sanitizeOSCMsg(raw string, maxBytes int) string {
	var b strings.Builder
	for _, r := range raw {
		if r < 0x20 || r == 0x7f {
			r = ' '
		}
		b.WriteRune(r)
	}
	cleaned := strings.TrimSpace(b.String())
	if len(cleaned) <= maxBytes {
		return cleaned
	}
	cut := cleaned[:maxBytes]
	for len(cut) > 0 && !utf8.ValidString(cut) {
		cut = cut[:len(cut)-1]
	}
	return cut
}

func formatOSC7501Blocked(reqID, repo, reviewURL string) string {
	id := sanitizeOSCID(reqID)
	msg := sanitizeOSCMsg(fmt.Sprintf("Approve %s (%s): %s", repo, id, reviewURL), 480)
	enc := base64.StdEncoding.EncodeToString([]byte(msg))
	return fmt.Sprintf("\x1b]7501;state=blocked:kind=permission:app=git-broker:id=git-broker/%s:msg=%s\x1b\\", id, enc)
}

func formatOSC7501Clear(reqID string) string {
	return fmt.Sprintf("\x1b]7501;state=clear:id=git-broker/%s\x1b\\", sanitizeOSCID(reqID))
}

func isCharDevice(f *os.File) bool {
	fi, err := f.Stat()
	return err == nil && (fi.Mode()&os.ModeCharDevice) != 0
}

func openOSC7501Writer() (io.Writer, func()) {
	noop := func() {}
	mode := os.Getenv("GIT_BROKER_OSC7501")
	if mode == "0" {
		return nil, noop
	}
	if isCharDevice(os.Stderr) {
		term := os.Getenv("TERM")
		if mode == "1" || (term != "" && term != "dumb") {
			return os.Stderr, noop
		}
	}
	if mode == "1" || os.Getenv("REX_BLOCK_ID") != "" || strings.Contains(os.Getenv("TERM"), "rex") {
		if f, err := os.OpenFile("/dev/tty", os.O_WRONLY, 0); err == nil {
			return f, func() { _ = f.Close() }
		}
	}
	return nil, noop
}

func allowedOriginForLease(res store.RedeemResult) (origin, proto, host string, err error) {
	switch res.Request.Forge {
	case "github":
		return "https://github.com", "https", "github.com", nil
	case "gitea":
		u, err := url.Parse(res.GiteaProxyURL)
		if err != nil || u.Scheme == "" || u.Host == "" {
			return "", "", "", fmt.Errorf("missing gitea_proxy_url for gitea lease")
		}
		return u.Scheme + "://" + u.Host, u.Scheme, u.Host, nil
	default:
		return "", "", "", fmt.Errorf("unsupported forge %q", res.Request.Forge)
	}
}

const credentialHelperScript = `#!/bin/sh
[ "$1" = "get" ] || exit 0
proto=""
host=""
while IFS= read -r line; do
  case "$line" in
    "") break ;;
    protocol=*) proto="${line#protocol=}" ;;
    host=*) host="${line#host=}" ;;
  esac
done
if [ "$proto" != "$GIT_BROKER_ALLOWED_PROTO" ] || [ "$host" != "$GIT_BROKER_ALLOWED_HOST" ]; then
  exit 1
fi
printf 'username=%s\npassword=%s\n' "$GIT_BROKER_USER" "$GIT_BROKER_TOKEN"
`

func writeCredentialHelper() (string, error) {
	f, err := os.CreateTemp("", "git-broker-cred-*")
	if err != nil {
		return "", err
	}
	path := f.Name()
	if err := f.Chmod(0o700); err != nil {
		_ = f.Close()
		_ = os.Remove(path)
		return "", err
	}
	if _, err := f.WriteString(credentialHelperScript); err != nil {
		_ = f.Close()
		_ = os.Remove(path)
		return "", err
	}
	if err := f.Close(); err != nil {
		_ = os.Remove(path)
		return "", err
	}
	return path, nil
}

func appendGitConfig(env []string, pairs [][2]string) []string {
	count := 0
	if raw := os.Getenv("GIT_CONFIG_COUNT"); raw != "" {
		if n, err := strconv.Atoi(raw); err == nil && n > 0 {
			count = n
		}
	}
	filtered := make([]string, 0, len(env)+len(pairs)*2+1)
	for _, kv := range env {
		if !strings.HasPrefix(kv, "GIT_CONFIG_COUNT=") {
			filtered = append(filtered, kv)
		}
	}
	for _, p := range pairs {
		filtered = append(filtered,
			fmt.Sprintf("GIT_CONFIG_KEY_%d=%s", count, p[0]),
			fmt.Sprintf("GIT_CONFIG_VALUE_%d=%s", count, p[1]),
		)
		count++
	}
	return append(filtered, fmt.Sprintf("GIT_CONFIG_COUNT=%d", count))
}

func buildGitConfigPairs(res store.RedeemResult, allowedOrigin, helperPath string, tf *tlsFiles) [][2]string {
	// Clear global credential.helper first, then bind our exact-host helper strictly to allowedOrigin.
	gitPairs := [][2]string{
		{"credential.helper", ""},
		{"credential." + allowedOrigin + ".helper", helperPath},
	}
	if res.Request.Forge == "gitea" && res.GiteaProxyURL != "" && res.GiteaOrigin != "" {
		gitPairs = append(gitPairs, [2]string{
			"url." + strings.TrimRight(res.GiteaProxyURL, "/") + "/.insteadOf",
			strings.TrimRight(res.GiteaOrigin, "/") + "/",
		})
	}
	if res.Request.Forge == "gitea" && strings.HasPrefix(res.GiteaProxyURL, "https://") && tf != nil {
		gitPairs = append(gitPairs,
			[2]string{"http." + allowedOrigin + ".sslCAInfo", tf.ca},
			[2]string{"http." + allowedOrigin + ".sslCert", tf.cert},
			[2]string{"http." + allowedOrigin + ".sslKey", tf.key},
		)
	}
	return gitPairs
}

func runWithToken(res store.RedeemResult, cmdArgs []string, tf *tlsFiles) error {
	allowedOrigin, allowedProto, allowedHost, err := allowedOriginForLease(res)
	if err != nil {
		return err
	}

	revokeOnce := func() {
		client, apiBase, _, err := requesterTransport(10 * time.Second)
		if err != nil {
			return
		}
		_ = doJSON(
			client,
			http.MethodPost,
			apiBase+"/v1/requests/"+url.PathEscape(res.Request.ID)+"/revoke",
			nil,
			nil,
		)
	}
	defer revokeOnce()

	helperPath, err := writeCredentialHelper()
	if err != nil {
		return err
	}
	defer os.Remove(helperPath)

	c := exec.Command(cmdArgs[0], cmdArgs[1:]...)
	c.Stdin = os.Stdin
	c.Stdout = os.Stdout
	c.Stderr = os.Stderr
	c.SysProcAttr = &syscall.SysProcAttr{Setpgid: true}

	gitPairs := buildGitConfigPairs(res, allowedOrigin, helperPath, tf)

	env := appendGitConfig(os.Environ(), gitPairs)
	env = append(env,
		"GIT_TERMINAL_PROMPT=0",
		"GIT_BROKER_ALLOWED_PROTO="+allowedProto,
		"GIT_BROKER_ALLOWED_HOST="+allowedHost,
		"GIT_BROKER_USER="+res.Request.TokenUsername,
		"GIT_BROKER_TOKEN="+res.Token,
	)
	if res.Request.Forge == "github" {
		env = append(env, "GH_TOKEN="+res.Token)
	}
	if res.Request.Forge == "gitea" && res.GiteaProxyURL != "" {
		env = append(env, "GIT_BROKER_GITEA_PROXY_URL="+strings.TrimRight(res.GiteaProxyURL, "/"))
	}
	c.Env = env

	if err := c.Start(); err != nil {
		return err
	}

	sigCh := make(chan os.Signal, 2)
	signal.Notify(sigCh, syscall.SIGINT, syscall.SIGTERM)
	defer signal.Stop(sigCh)

	doneCh := make(chan error, 1)
	go func() {
		doneCh <- c.Wait()
	}()

	select {
	case err := <-doneCh:
		return err
	case sig := <-sigCh:
		_ = syscall.Kill(-c.Process.Pid, sig.(syscall.Signal))
		select {
		case <-doneCh:
		case <-time.After(3 * time.Second):
			_ = syscall.Kill(-c.Process.Pid, syscall.SIGKILL)
			<-doneCh
		}
		return fmt.Errorf("interrupted by %s; lease revoked", sig)
	}
}

func cmdRequesterRevoke(args []string) error {
	if len(args) != 1 {
		return fmt.Errorf("expected request id")
	}
	client, apiBase, _, err := requesterTransport(15 * time.Second)
	if err != nil {
		return err
	}
	var out map[string]any
	endpoint := apiBase + "/v1/requests/" + url.PathEscape(args[0]) + "/revoke"
	if err := doJSON(client, http.MethodPost, endpoint, nil, &out); err != nil {
		return err
	}
	fmt.Printf("Revoked %s\n", args[0])
	return nil
}

func cmdHashPassword() error {
	reader := bufio.NewReader(os.Stdin)
	line, err := reader.ReadString('\n')
	if err != nil && !errors.Is(err, io.EOF) {
		return fmt.Errorf("read password from stdin: %w", err)
	}
	pw := strings.TrimRight(line, "\r\n")
	if pw == "" {
		return fmt.Errorf("empty password on stdin")
	}
	encoded, err := web.HashPassword(pw)
	if err != nil {
		return err
	}
	fmt.Println(encoded)
	return nil
}

func cmdRevoke(args []string, sock string) error {
	if len(args) != 1 {
		return fmt.Errorf("expected request id")
	}
	var out map[string]any
	endpoint := "http://unix/v1/requests/" + url.PathEscape(args[0]) + "/revoke"
	if err := doJSON(unixClient(sock, 15*time.Second), http.MethodPost, endpoint, nil, &out); err != nil {
		return err
	}
	fmt.Printf("Revoked %s\n", args[0])
	return nil
}

func cmdList(_ []string) error {
	var out struct {
		Requests []store.Request `json:"requests"`
	}
	if err := doJSON(unixClient(adminSocket(), 15*time.Second), http.MethodGet, "http://unix/v1/requests", nil, &out); err != nil {
		return err
	}
	for _, r := range out.Requests {
		who := r.RequesterID
		if who == "" {
			who = fmt.Sprintf("uid:%d", r.RequesterUID)
		}
		fmt.Printf("%-16s  %-8s  %-6s  %-20s  %-24s  %s\n", r.ID, r.Status, r.Forge, who, r.Repo, r.Reason)
	}
	return nil
}

func cmdShow(args []string) error {
	if len(args) != 1 {
		return fmt.Errorf("expected request id")
	}
	var out map[string]any
	endpoint := "http://unix/v1/requests/" + url.PathEscape(args[0])
	if err := doJSON(unixClient(adminSocket(), 15*time.Second), http.MethodGet, endpoint, nil, &out); err != nil {
		return err
	}
	enc := json.NewEncoder(os.Stdout)
	enc.SetIndent("", "  ")
	return enc.Encode(out)
}

func cmdApprove(args []string) error {
	if len(args) < 1 {
		return fmt.Errorf("expected request id")
	}
	id := args[0]
	fs := flag.NewFlagSet("approve", flag.ContinueOnError)
	permStr := fs.String("perm", "", "optional narrowed permissions (k:v,...)")
	ttlStr := fs.String("ttl", "", "optional narrowed TTL")
	note := fs.String("note", "", "optional operator note")
	if err := fs.Parse(args[1:]); err != nil {
		return err
	}

	payload := map[string]any{"note": *note}
	if *permStr != "" {
		perms, err := parsePerms(*permStr)
		if err != nil {
			return err
		}
		payload["permissions"] = perms
	}
	if *ttlStr != "" {
		d, err := time.ParseDuration(*ttlStr)
		if err != nil {
			return fmt.Errorf("invalid --ttl: %w", err)
		}
		payload["ttl_seconds"] = int(d.Seconds())
	}
	var out map[string]any
	endpoint := "http://unix/v1/requests/" + url.PathEscape(id) + "/approve"
	if err := doJSON(unixClient(adminSocket(), 20*time.Second), http.MethodPost, endpoint, payload, &out); err != nil {
		return err
	}
	fmt.Printf("Approved %s\n", id)
	return nil
}

func cmdReject(args []string) error {
	if len(args) < 1 {
		return fmt.Errorf("expected request id")
	}
	id := args[0]
	fs := flag.NewFlagSet("reject", flag.ContinueOnError)
	reason := fs.String("reason", "", "feedback for Hermes")
	if err := fs.Parse(args[1:]); err != nil {
		return err
	}
	if strings.TrimSpace(*reason) == "" {
		return fmt.Errorf("--reason is required")
	}
	var out map[string]any
	endpoint := "http://unix/v1/requests/" + url.PathEscape(id) + "/reject"
	if err := doJSON(unixClient(adminSocket(), 15*time.Second), http.MethodPost, endpoint, map[string]any{
		"reason": *reason,
	}, &out); err != nil {
		return err
	}
	fmt.Printf("Rejected %s\n", id)
	return nil
}
