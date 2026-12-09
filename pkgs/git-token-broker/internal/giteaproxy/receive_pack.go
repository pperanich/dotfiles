package giteaproxy

import (
	"bytes"
	"fmt"
	"io"
	"mime"
	"net/http"
	"strings"
)

const (
	maxReceivePackHeaderBytes = 256 << 10
	maxReceivePackCommands    = 256
	maxReceivePackShallow     = 1024
	maxPktLineLen             = 65520
)

type readCloser struct {
	io.Reader
	io.Closer
}

type refCommand struct {
	oldOID string
	newOID string
	ref    string
}

func validateReceivePackHeaders(r *http.Request) error {
	for _, raw := range r.Header.Values("Content-Encoding") {
		parts := strings.Split(raw, ",")
		for _, p := range parts {
			if !strings.EqualFold(strings.TrimSpace(p), "identity") {
				return fmt.Errorf("unsupported Content-Encoding %q on branch-guarded git-receive-pack", raw)
			}
		}
	}
	cts := r.Header.Values("Content-Type")
	if len(cts) != 1 {
		return fmt.Errorf("expected single Content-Type header on git-receive-pack")
	}
	mt, _, err := mime.ParseMediaType(cts[0])
	if err != nil || mt != "application/x-git-receive-pack-request" {
		return fmt.Errorf("invalid Content-Type %q on git-receive-pack", cts[0])
	}
	return nil
}

// inspectReceivePack enforces non-protected branch updates while streaming the packfile body untouched.
func inspectReceivePack(r *http.Request, lease Lease) error {
	if len(lease.ProtectedRefs) == 0 {
		return fmt.Errorf("branch guard active without protected refs")
	}
	if r.Body == nil {
		return fmt.Errorf("empty git-receive-pack request body")
	}
	if err := validateReceivePackHeaders(r); err != nil {
		return err
	}

	origBody := r.Body
	var prefix bytes.Buffer
	limited := &io.LimitedReader{R: origBody, N: maxReceivePackHeaderBytes}
	tee := io.TeeReader(limited, &prefix)

	var (
		commands     []refCommand
		oidLen       int
		shallowCount int
		lenBuf       [4]byte
	)

	for {
		if _, err := io.ReadFull(tee, lenBuf[:]); err != nil {
			if limited.N == 0 {
				return fmt.Errorf("git-receive-pack header exceeds %d bytes", maxReceivePackHeaderBytes)
			}
			return fmt.Errorf("truncated git-receive-pack pkt-line header: %w", err)
		}
		pktLen, err := parsePktLen(lenBuf)
		if err != nil {
			return err
		}
		if pktLen == 0 {
			break
		}
		if pktLen < 4 || pktLen > maxPktLineLen {
			return fmt.Errorf("invalid git-receive-pack pkt-line length %d", pktLen)
		}
		payloadLen := pktLen - 4
		if int64(payloadLen) > limited.N {
			return fmt.Errorf("git-receive-pack header exceeds %d bytes", maxReceivePackHeaderBytes)
		}
		payload := make([]byte, payloadLen)
		if _, err := io.ReadFull(tee, payload); err != nil {
			return fmt.Errorf("truncated git-receive-pack pkt-line payload: %w", err)
		}

		raw := string(payload)
		if len(commands) == 0 && strings.HasPrefix(raw, "shallow ") {
			shallowCount++
			if shallowCount > maxReceivePackShallow {
				return fmt.Errorf("too many shallow lines in git-receive-pack")
			}
			oid := strings.TrimPrefix(strings.TrimSuffix(raw, "\n"), "shallow ")
			if !isLowerHexOID(oid) {
				return fmt.Errorf("invalid shallow object ID in git-receive-pack")
			}
			if oidLen == 0 {
				oidLen = len(oid)
			} else if len(oid) != oidLen {
				return fmt.Errorf("inconsistent shallow object ID length in git-receive-pack")
			}
			continue
		}

		cmdPart := raw
		if len(commands) == 0 {
			if idx := strings.IndexByte(raw, 0); idx >= 0 {
				cmdPart = raw[:idx]
				caps := strings.TrimSuffix(raw[idx+1:], "\n")
				if hasControlByte(caps) {
					return fmt.Errorf("invalid control byte in git-receive-pack capabilities")
				}
			} else {
				cmdPart = strings.TrimSuffix(raw, "\n")
			}
		} else {
			if strings.IndexByte(raw, 0) >= 0 {
				return fmt.Errorf("unexpected NUL byte in git-receive-pack command")
			}
			cmdPart = strings.TrimSuffix(raw, "\n")
		}
		if hasControlByte(cmdPart) {
			return fmt.Errorf("invalid control byte in git-receive-pack command")
		}
		fields := strings.Split(cmdPart, " ")
		if len(fields) != 3 {
			return fmt.Errorf("malformed git-receive-pack command")
		}
		oldOID, newOID, refName := fields[0], fields[1], fields[2]
		if !isLowerHexOID(oldOID) || !isLowerHexOID(newOID) || len(oldOID) != len(newOID) {
			return fmt.Errorf("invalid object ID in git-receive-pack command")
		}
		if oidLen == 0 {
			oidLen = len(oldOID)
		} else if len(oldOID) != oidLen {
			return fmt.Errorf("inconsistent object ID length in git-receive-pack")
		}
		commands = append(commands, refCommand{oldOID: oldOID, newOID: newOID, ref: refName})
		if len(commands) > maxReceivePackCommands {
			return fmt.Errorf("too many ref updates in git-receive-pack")
		}
	}

	if len(commands) == 0 {
		return fmt.Errorf("git-receive-pack contained no ref update commands")
	}
	for _, cmd := range commands {
		if lease.DenyBranchDelete && isZeroOID(cmd.newOID) {
			return fmt.Errorf("branch deletion of %q requires explicit human approval", cmd.ref)
		}
		if err := validateAllowedBranchRef(cmd.ref, lease.ProtectedRefs); err != nil {
			return err
		}
	}

	r.Body = readCloser{
		Reader: io.MultiReader(bytes.NewReader(prefix.Bytes()), origBody),
		Closer: origBody,
	}
	return nil
}

func parsePktLen(buf [4]byte) (int, error) {
	val := 0
	for _, b := range buf {
		val <<= 4
		switch {
		case b >= '0' && b <= '9':
			val |= int(b - '0')
		case b >= 'a' && b <= 'f':
			val |= int(b-'a') + 10
		case b >= 'A' && b <= 'F':
			val |= int(b-'A') + 10
		default:
			return 0, fmt.Errorf("non-hex pkt-line length in git-receive-pack")
		}
	}
	return val, nil
}

func isLowerHexOID(s string) bool {
	if len(s) != 40 && len(s) != 64 {
		return false
	}
	for i := 0; i < len(s); i++ {
		c := s[i]
		if !((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f')) {
			return false
		}
	}
	return true
}

func isZeroOID(s string) bool {
	for i := 0; i < len(s); i++ {
		if s[i] != '0' {
			return false
		}
	}
	return len(s) > 0
}

func hasControlByte(s string) bool {
	for i := 0; i < len(s); i++ {
		if s[i] < 0x20 || s[i] == 0x7f {
			return true
		}
	}
	return false
}

func validateAllowedBranchRef(ref string, protectedRefs []string) error {
	if !strings.HasPrefix(ref, "refs/heads/") {
		return fmt.Errorf("ref update %q blocked: only refs/heads/* branch pushes are auto-approved (request human approval with --branch %s)", ref, ref)
	}
	name := strings.TrimPrefix(ref, "refs/heads/")
	if name == "" || len(name) > 255 {
		return fmt.Errorf("invalid branch ref %q", ref)
	}
	if strings.Contains(name, "..") || strings.Contains(name, "@{") {
		return fmt.Errorf("invalid branch ref %q", ref)
	}
	for i := 0; i < len(name); i++ {
		c := name[i]
		if c <= 0x20 || c == 0x7f || strings.IndexByte("~^:?*[\\", c) >= 0 {
			return fmt.Errorf("invalid branch ref %q", ref)
		}
	}
	for _, seg := range strings.Split(name, "/") {
		if seg == "" || seg == "." || seg == ".." ||
			strings.HasPrefix(seg, ".") || strings.HasSuffix(seg, ".") || strings.HasSuffix(seg, ".lock") {
			return fmt.Errorf("invalid branch ref %q", ref)
		}
	}
	for _, prot := range protectedRefs {
		canonical := strings.TrimSpace(prot)
		if canonical == "" {
			return fmt.Errorf("empty protected ref in branch guard")
		}
		if !strings.HasPrefix(canonical, "refs/") {
			canonical = "refs/heads/" + canonical
		}
		if strings.EqualFold(ref, canonical) {
			return fmt.Errorf("branch guard rejected ref update %q: protected branch requires explicit human approval (re-run with --branch %s)", ref, name)
		}
	}
	return nil
}
