//go:build darwin

package peercred

import (
	"fmt"
	"net"
	"syscall"
	"unsafe"
)

const (
	solLocal       = 0
	localPeerCred  = 1
	xucredVersion0 = 0
)

// Matches macOS <sys/ucred.h> struct xucred (76 bytes on darwin/arm64 & darwin/amd64).
type xucred struct {
	Version uint32
	UID     uint32
	Ngroups int16
	_       uint16
	Groups  [16]uint32
}

func peerUID(uc *net.UnixConn) (uint32, error) {
	raw, err := uc.SyscallConn()
	if err != nil {
		return 0, fmt.Errorf("peercred: syscall conn: %w", err)
	}
	var (
		cred    xucred
		sockErr error
	)
	expectedSize := uint32(unsafe.Sizeof(cred))
	if err := raw.Control(func(fd uintptr) {
		size := expectedSize
		_, _, errno := syscall.Syscall6(
			syscall.SYS_GETSOCKOPT,
			fd,
			uintptr(solLocal),
			uintptr(localPeerCred),
			uintptr(unsafe.Pointer(&cred)),
			uintptr(unsafe.Pointer(&size)),
			0,
		)
		if errno != 0 {
			sockErr = errno
			return
		}
		if size != expectedSize {
			sockErr = fmt.Errorf("unexpected xucred size %d (want %d)", size, expectedSize)
		}
	}); err != nil {
		return 0, fmt.Errorf("peercred: control: %w", err)
	}
	if sockErr != nil {
		return 0, fmt.Errorf("peercred: getsockopt LOCAL_PEERCRED: %w", sockErr)
	}
	if cred.Version != xucredVersion0 {
		return 0, fmt.Errorf("peercred: unexpected xucred version %d", cred.Version)
	}
	return cred.UID, nil
}
