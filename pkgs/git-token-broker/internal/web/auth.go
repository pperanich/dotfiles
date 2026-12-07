package web

import (
	"crypto/hmac"
	"crypto/pbkdf2"
	"crypto/rand"
	"crypto/sha1"
	"crypto/sha256"
	"encoding/base32"
	"encoding/base64"
	"encoding/binary"
	"encoding/hex"
	"fmt"
	"log"
	"net/http"
	"os"
	"strconv"
	"strings"
	"sync"
	"time"

	"github.com/pperanich/dotfiles/pkgs/git-token-broker/internal/config"
)

const (
	pbkdf2Scheme     = "pbkdf2-sha256"
	pbkdf2Iterations = 600000
	pbkdf2MinIter    = 100000
	pbkdf2SaltBytes  = 16
	pbkdf2KeyBytes   = 32

	loginRateWindow     = 5 * time.Minute
	loginRateMaxFails   = 8
	loginRateMaxBuckets = 256
	maxActiveSessions   = 32
	totpPeriodSec       = 30
)

var dummyPasswordHash = mustDummyHash()

func mustDummyHash() string {
	h, err := HashPassword("git-token-broker-dummy-constant-time-verify")
	if err != nil {
		panic(err)
	}
	return h
}

// HashPassword encodes a password using PBKDF2-HMAC-SHA256 with a random 16-byte salt.
func HashPassword(password string) (string, error) {
	if password == "" {
		return "", fmt.Errorf("password must be non-empty")
	}
	salt := make([]byte, pbkdf2SaltBytes)
	if _, err := rand.Read(salt); err != nil {
		return "", fmt.Errorf("generate salt: %w", err)
	}
	dk, err := pbkdf2.Key(sha256.New, password, salt, pbkdf2Iterations, pbkdf2KeyBytes)
	if err != nil {
		return "", fmt.Errorf("derive key: %w", err)
	}
	return fmt.Sprintf("%s$%d$%s$%s",
		pbkdf2Scheme,
		pbkdf2Iterations,
		base64.RawStdEncoding.EncodeToString(salt),
		base64.RawStdEncoding.EncodeToString(dk),
	), nil
}

// VerifyPassword performs a constant-time PBKDF2-HMAC-SHA256 check against an encoded hash.
func VerifyPassword(password, encoded string) bool {
	parts := strings.Split(strings.TrimSpace(encoded), "$")
	if len(parts) != 4 || parts[0] != pbkdf2Scheme {
		return false
	}
	iter, err := strconv.Atoi(parts[1])
	if err != nil || iter < pbkdf2MinIter || iter > 5000000 {
		return false
	}
	salt, err := base64.RawStdEncoding.DecodeString(parts[2])
	if err != nil || len(salt) < 8 {
		return false
	}
	expected, err := base64.RawStdEncoding.DecodeString(parts[3])
	if err != nil || len(expected) < 16 {
		return false
	}
	actual, err := pbkdf2.Key(sha256.New, password, salt, iter, len(expected))
	if err != nil {
		return false
	}
	return hmac.Equal(actual, expected)
}

func computeTOTP(secret []byte, step int64) string {
	var buf [8]byte
	binary.BigEndian.PutUint64(buf[:], uint64(step))
	mac := hmac.New(sha1.New, secret)
	mac.Write(buf[:])
	sum := mac.Sum(nil)
	offset := sum[len(sum)-1] & 0x0f
	code := (binary.BigEndian.Uint32(sum[offset:offset+4]) & 0x7fffffff) % 1000000
	return fmt.Sprintf("%06d", code)
}

type authSession struct {
	id        string
	username  string
	createdAt time.Time
	lastSeen  time.Time
	expiresAt time.Time
}

type authManager struct {
	mu           sync.Mutex
	username     string
	passwordHash string
	cookieSecret []byte
	cookieName   string
	secureCookie bool
	totpSecret   []byte
	lastTOTPStep int64
	sessionTTL   time.Duration
	idleTTL      time.Duration
	sessions     map[string]*authSession
	failBuckets  map[string][]time.Time
	now          func() time.Time
}

func newAuthManager(cfg *config.WebAuthConfig, secureCookie bool) (*authManager, error) {
	rawHash, err := os.ReadFile(cfg.PasswordHashFile)
	if err != nil {
		return nil, fmt.Errorf("read web_auth password hash: %w", err)
	}
	pwHash := strings.TrimSpace(string(rawHash))
	if !strings.HasPrefix(pwHash, pbkdf2Scheme+"$") {
		return nil, fmt.Errorf("web_auth password hash must use %s format", pbkdf2Scheme)
	}
	rawSec, err := os.ReadFile(cfg.SessionSecretFile)
	if err != nil {
		return nil, fmt.Errorf("read web_auth session secret: %w", err)
	}
	secBytes := []byte(strings.TrimSpace(string(rawSec)))
	if len(secBytes) < 16 {
		return nil, fmt.Errorf("web_auth session secret must be at least 16 bytes")
	}

	// Derive cookie signing key from both secret and password hash so rotation ends sessions.
	kdf := hmac.New(sha256.New, secBytes)
	kdf.Write([]byte("git-broker-web-session\x00"))
	kdf.Write([]byte(cfg.Username))
	kdf.Write([]byte("\x00"))
	kdf.Write([]byte(pwHash))
	cookieSecret := kdf.Sum(nil)

	var totpSecret []byte
	if cfg.TOTPSecretFile != "" {
		rawTOTP, err := os.ReadFile(cfg.TOTPSecretFile)
		if err != nil {
			return nil, fmt.Errorf("read web_auth totp secret: %w", err)
		}
		cleaned := strings.ToUpper(strings.ReplaceAll(strings.TrimSpace(string(rawTOTP)), " ", ""))
		cleaned = strings.TrimRight(cleaned, "=")
		decoded, err := base32.StdEncoding.WithPadding(base32.NoPadding).DecodeString(cleaned)
		if err != nil || len(decoded) < 10 {
			return nil, fmt.Errorf("invalid base32 web_auth totp secret")
		}
		totpSecret = decoded
	}

	name := "gitbroker_session"
	if secureCookie {
		name = "__Host-gitbroker_session"
	}
	return &authManager{
		username:     cfg.Username,
		passwordHash: pwHash,
		cookieSecret: cookieSecret,
		cookieName:   name,
		secureCookie: secureCookie,
		totpSecret:   totpSecret,
		sessionTTL:   time.Duration(cfg.SessionTTLSec) * time.Second,
		idleTTL:      time.Duration(cfg.IdleTTLSec) * time.Second,
		sessions:     make(map[string]*authSession),
		failBuckets:  make(map[string][]time.Time),
		now:          time.Now,
	}, nil
}

func (a *authManager) requiresTOTP() bool {
	return len(a.totpSecret) > 0
}

func (a *authManager) signID(sid string) string {
	mac := hmac.New(sha256.New, a.cookieSecret)
	mac.Write([]byte(sid))
	return sid + "." + hex.EncodeToString(mac.Sum(nil))
}

func (a *authManager) parseCookie(val string) (string, bool) {
	sid, sig, ok := strings.Cut(val, ".")
	if !ok || sid == "" || sig == "" {
		return "", false
	}
	expected := a.signID(sid)
	if !hmac.Equal([]byte(expected), []byte(val)) {
		return "", false
	}
	return sid, true
}

func (a *authManager) currentSession(r *http.Request) (*authSession, bool) {
	c, err := r.Cookie(a.cookieName)
	if err != nil || c.Value == "" {
		return nil, false
	}
	sid, ok := a.parseCookie(c.Value)
	if !ok {
		return nil, false
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	now := a.now().UTC()
	sess, exists := a.sessions[sid]
	if !exists {
		return nil, false
	}
	if !now.Before(sess.expiresAt) || now.Sub(sess.lastSeen) > a.idleTTL {
		delete(a.sessions, sid)
		return nil, false
	}
	sess.lastSeen = now
	cp := *sess
	return &cp, true
}

func (a *authManager) isRateLimited(ip string) bool {
	a.mu.Lock()
	defer a.mu.Unlock()
	now := a.now().UTC()
	cutoff := now.Add(-loginRateWindow)
	key := ip
	if key == "" {
		key = "_unknown_"
	}
	kept := a.pruneSlice(a.failBuckets[key], cutoff)
	if len(kept) == 0 {
		delete(a.failBuckets, key)
		return false
	}
	a.failBuckets[key] = kept
	return len(kept) >= loginRateMaxFails
}

func (a *authManager) recordFailure(ip string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	now := a.now().UTC()
	cutoff := now.Add(-loginRateWindow)
	key := ip
	if key == "" {
		key = "_unknown_"
	}
	if _, exists := a.failBuckets[key]; !exists && len(a.failBuckets) >= loginRateMaxBuckets {
		for k, times := range a.failBuckets {
			pruned := a.pruneSlice(times, cutoff)
			if len(pruned) == 0 {
				delete(a.failBuckets, k)
			} else {
				a.failBuckets[k] = pruned
			}
		}
		if len(a.failBuckets) >= loginRateMaxBuckets {
			for k := range a.failBuckets {
				delete(a.failBuckets, k)
				break
			}
		}
	}
	a.failBuckets[key] = append(a.pruneSlice(a.failBuckets[key], cutoff), now)
}

func (a *authManager) clearFailures(ip string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	delete(a.failBuckets, ip)
}

func (a *authManager) pruneSlice(times []time.Time, cutoff time.Time) []time.Time {
	out := times[:0]
	for _, ts := range times {
		if ts.After(cutoff) {
			out = append(out, ts)
		}
	}
	return out
}

func (a *authManager) verifyTOTP(code string) bool {
	if len(a.totpSecret) == 0 {
		return true
	}
	cleaned := strings.ReplaceAll(strings.TrimSpace(code), " ", "")
	if len(cleaned) != 6 {
		return false
	}
	a.mu.Lock()
	defer a.mu.Unlock()
	curStep := a.now().UTC().Unix() / totpPeriodSec
	for _, delta := range []int64{-1, 0, 1} {
		step := curStep + delta
		if step <= a.lastTOTPStep {
			continue
		}
		expected := computeTOTP(a.totpSecret, step)
		if hmac.Equal([]byte(expected), []byte(cleaned)) {
			a.lastTOTPStep = step
			return true
		}
	}
	return false
}

func (a *authManager) authenticate(clientIP, username, password, totpCode string) (*authSession, int, string) {
	if a.isRateLimited(clientIP) {
		log.Printf("git-token-broker: web login rate-limited ip=%s", clientIP)
		return nil, http.StatusTooManyRequests, "Too many failed login attempts. Try again in a few minutes."
	}
	userOK := hmac.Equal([]byte(username), []byte(a.username))
	targetHash := dummyPasswordHash
	if userOK {
		targetHash = a.passwordHash
	}
	pwOK := VerifyPassword(password, targetHash)
	if !userOK || !pwOK {
		a.recordFailure(clientIP)
		log.Printf("git-token-broker: web login failed ip=%s reason=bad_credentials", clientIP)
		return nil, http.StatusUnauthorized, "Invalid username or password."
	}
	if !a.verifyTOTP(totpCode) {
		a.recordFailure(clientIP)
		log.Printf("git-token-broker: web login failed ip=%s reason=bad_totp", clientIP)
		return nil, http.StatusUnauthorized, "Invalid or reused authenticator code."
	}
	a.clearFailures(clientIP)

	rawID := make([]byte, 32)
	if _, err := rand.Read(rawID); err != nil {
		return nil, http.StatusInternalServerError, "Could not create session."
	}
	sid := hex.EncodeToString(rawID)

	a.mu.Lock()
	defer a.mu.Unlock()
	now := a.now().UTC()
	for k, existing := range a.sessions {
		if !now.Before(existing.expiresAt) || now.Sub(existing.lastSeen) > a.idleTTL {
			delete(a.sessions, k)
		}
	}
	for len(a.sessions) >= maxActiveSessions {
		var oldestID string
		var oldestTime time.Time
		for k, existing := range a.sessions {
			if oldestID == "" || existing.lastSeen.Before(oldestTime) {
				oldestID = k
				oldestTime = existing.lastSeen
			}
		}
		delete(a.sessions, oldestID)
	}
	sess := &authSession{
		id:        sid,
		username:  a.username,
		createdAt: now,
		lastSeen:  now,
		expiresAt: now.Add(a.sessionTTL),
	}
	a.sessions[sid] = sess
	cp := *sess
	return &cp, http.StatusOK, ""
}

func (a *authManager) setCookie(w http.ResponseWriter, sess *authSession) {
	http.SetCookie(w, &http.Cookie{
		Name:     a.cookieName,
		Value:    a.signID(sess.id),
		Path:     "/",
		HttpOnly: true,
		Secure:   a.secureCookie,
		SameSite: http.SameSiteStrictMode,
		MaxAge:   int(a.sessionTTL.Seconds()),
	})
}

func (a *authManager) clearCookie(w http.ResponseWriter) {
	http.SetCookie(w, &http.Cookie{
		Name:     a.cookieName,
		Value:    "",
		Path:     "/",
		HttpOnly: true,
		Secure:   a.secureCookie,
		SameSite: http.SameSiteStrictMode,
		MaxAge:   -1,
	})
}

func (a *authManager) revoke(sid string) {
	a.mu.Lock()
	defer a.mu.Unlock()
	delete(a.sessions, sid)
}

func clientIPFromRequest(r *http.Request) string {
	// web.sock only accepts verified Caddy peer UIDs, which overwrite X-Forwarded-For.
	if xff := strings.TrimSpace(r.Header.Get("X-Forwarded-For")); xff != "" {
		first, _, _ := strings.Cut(xff, ",")
		return strings.TrimSpace(first)
	}
	return strings.TrimSpace(r.RemoteAddr)
}

func safeNextPath(raw string) string {
	s := strings.TrimSpace(raw)
	if s == "" || !strings.HasPrefix(s, "/") || strings.HasPrefix(s, "//") {
		return "/"
	}
	if strings.ContainsAny(s, "\r\n\\") {
		return "/"
	}
	return s
}
