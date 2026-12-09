package giteaproxy

import (
	"fmt"
	"net/http"
	"regexp"
	"strings"
)

var (
	hexSHAPattern     = regexp.MustCompile(`^[0-9a-fA-F]{4,64}$`)
	workflowIDPattern = regexp.MustCompile(`^[A-Za-z0-9._-]+$`)
)

func isReadMethod(method string) bool {
	return method == http.MethodGet || method == http.MethodHead
}

func isSafeWorkflowID(seg string) bool {
	return seg != "" && seg != "." && seg != ".." &&
		!strings.Contains(seg, "..") && workflowIDPattern.MatchString(seg)
}

func isSafeRefPath(ref string) bool {
	if ref == "" || len(ref) > 255 || strings.HasPrefix(ref, "/") || strings.HasSuffix(ref, "/") {
		return false
	}
	if strings.Contains(ref, "//") || strings.Contains(ref, "..") || strings.Contains(ref, "@{") {
		return false
	}
	for i := 0; i < len(ref); i++ {
		c := ref[i]
		if c <= 0x20 || c == 0x7f || strings.IndexByte("~^:?*[\\", c) >= 0 {
			return false
		}
	}
	for _, seg := range strings.Split(ref, "/") {
		if seg == "" || seg == "." || seg == ".." {
			return false
		}
	}
	return true
}

// authorizeActionsAPI allowlists strictly read-only CI routes (never secrets, variables, or runners).
func authorizeActionsAPI(method, tail string, perms map[string]string) error {
	if !isReadMethod(method) {
		return fmt.Errorf("method %s not allowed on /actions", method)
	}
	if !hasRead(perms, "actions") {
		return fmt.Errorf("lease lacks actions:read")
	}
	if !strings.HasPrefix(tail, "/") {
		return fmt.Errorf("disallowed actions API path /actions%s", tail)
	}
	segs := strings.Split(strings.TrimPrefix(tail, "/"), "/")
	switch len(segs) {
	case 1:
		switch segs[0] {
		case "runs", "jobs", "tasks", "workflows", "artifacts":
			return nil
		}
	case 2:
		if (segs[0] == "runs" || segs[0] == "jobs" || segs[0] == "artifacts") && numericSegment.MatchString(segs[1]) {
			return nil
		}
		if segs[0] == "workflows" && isSafeWorkflowID(segs[1]) {
			return nil
		}
	case 3:
		if segs[0] == "runs" && numericSegment.MatchString(segs[1]) &&
			(segs[2] == "jobs" || segs[2] == "logs" || segs[2] == "artifacts") {
			return nil
		}
		if segs[0] == "jobs" && numericSegment.MatchString(segs[1]) && segs[2] == "logs" {
			return nil
		}
		if segs[0] == "artifacts" && numericSegment.MatchString(segs[1]) && segs[2] == "zip" {
			return nil
		}
		if segs[0] == "workflows" && isSafeWorkflowID(segs[1]) && segs[2] == "runs" {
			return nil
		}
	case 4:
		if segs[0] == "runs" && numericSegment.MatchString(segs[1]) && segs[2] == "attempts" && numericSegment.MatchString(segs[3]) {
			return nil
		}
	case 5:
		if segs[0] == "runs" && numericSegment.MatchString(segs[1]) && segs[2] == "attempts" && numericSegment.MatchString(segs[3]) && segs[4] == "jobs" {
			return nil
		}
	}
	return fmt.Errorf("disallowed actions API path /actions%s", tail)
}

func isArtifactZipPath(path, repo string) bool {
	prefix := "/api/v1/repos/" + repo + "/actions/artifacts/"
	rest, ok := strings.CutPrefix(path, prefix)
	if !ok {
		return false
	}
	id, ok := strings.CutSuffix(rest, "/zip")
	return ok && numericSegment.MatchString(id)
}

func authorizeStatusesAPI(method, tail string, perms map[string]string) error {
	if !isReadMethod(method) {
		return fmt.Errorf("method %s not allowed on /statuses", method)
	}
	if !hasRead(perms, "statuses") {
		return fmt.Errorf("lease lacks statuses:read")
	}
	if strings.HasPrefix(tail, "/") && hexSHAPattern.MatchString(strings.TrimPrefix(tail, "/")) {
		return nil
	}
	return fmt.Errorf("disallowed statuses API path /statuses%s", tail)
}

func authorizeCommitsAPI(method, tail string, perms map[string]string) error {
	if !isReadMethod(method) {
		return fmt.Errorf("method %s not allowed on /commits", method)
	}
	if tail == "" {
		if !hasRead(perms, "contents") {
			return fmt.Errorf("lease lacks contents:read")
		}
		return nil
	}
	if !strings.HasPrefix(tail, "/") {
		return fmt.Errorf("disallowed commits API path /commits%s", tail)
	}
	rest := strings.TrimPrefix(tail, "/")
	if ref, ok := strings.CutSuffix(rest, "/status"); ok && isSafeRefPath(ref) {
		if !hasRead(perms, "statuses") {
			return fmt.Errorf("lease lacks statuses:read")
		}
		return nil
	}
	if ref, ok := strings.CutSuffix(rest, "/statuses"); ok && isSafeRefPath(ref) {
		if !hasRead(perms, "statuses") {
			return fmt.Errorf("lease lacks statuses:read")
		}
		return nil
	}
	if sha, ok := strings.CutSuffix(rest, "/pull"); ok && hexSHAPattern.MatchString(sha) {
		if !hasRead(perms, "contents") {
			return fmt.Errorf("lease lacks contents:read")
		}
		return nil
	}
	return fmt.Errorf("disallowed commits API path /commits%s", tail)
}

func authorizeGitCommitsAPI(method, tail string, perms map[string]string) error {
	if !isReadMethod(method) {
		return fmt.Errorf("method %s not allowed on /git/commits", method)
	}
	if !hasRead(perms, "contents") {
		return fmt.Errorf("lease lacks contents:read")
	}
	if strings.HasPrefix(tail, "/") && hexSHAPattern.MatchString(strings.TrimPrefix(tail, "/")) {
		return nil
	}
	return fmt.Errorf("disallowed git commits API path /git/commits%s", tail)
}
