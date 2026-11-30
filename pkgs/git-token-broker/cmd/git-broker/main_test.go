package main

import (
	"os"
	"os/exec"
	"strings"
	"testing"
)

func TestCredentialHelperExactProtocolAndHostMatch(t *testing.T) {
	helperPath, err := writeCredentialHelper()
	if err != nil {
		t.Fatalf("writeCredentialHelper: %v", err)
	}
	defer os.Remove(helperPath)

	runHelper := func(arg, stdin string) (string, error) {
		c := exec.Command(helperPath, arg)
		c.Stdin = strings.NewReader(stdin)
		c.Env = append(os.Environ(),
			"GIT_BROKER_ALLOWED_PROTO=https",
			"GIT_BROKER_ALLOWED_HOST=github.com",
			"GIT_BROKER_USER=x-access-token",
			"GIT_BROKER_TOKEN=ghs_secret_123",
		)
		out, err := c.CombinedOutput()
		return string(out), err
	}

	// Exact protocol + host succeeds.
	out, err := runHelper("get", "protocol=https\nhost=github.com\n\n")
	if err != nil {
		t.Fatalf("expected match to succeed, got %v (%q)", err, out)
	}
	if !strings.Contains(out, "username=x-access-token\n") || !strings.Contains(out, "password=ghs_secret_123\n") {
		t.Fatalf("unexpected helper output: %q", out)
	}

	// Substring/spoofed hosts and wrong protocol MUST be rejected without printing token.
	for _, badInput := range []string{
		"protocol=https\nhost=github.com.evil.example\n\n",
		"protocol=https\nhost=evil.example\npath=github.com/x\n\n",
		"protocol=http\nhost=github.com\n\n",
		"protocol=https\nhost=sub.github.com\n\n",
		"protocol=https\n\n",
	} {
		out, err := runHelper("get", badInput)
		if err == nil {
			t.Errorf("expected helper to reject %q, got output %q", badInput, out)
		}
		if strings.Contains(out, "ghs_secret_123") {
			t.Errorf("token leaked on rejected input %q", badInput)
		}
	}

	// Non-get operations (store/erase) are no-ops and never print token.
	out, err = runHelper("store", "protocol=https\nhost=github.com\n\n")
	if err != nil || out != "" {
		t.Fatalf("expected store no-op, got err=%v out=%q", err, out)
	}
}
