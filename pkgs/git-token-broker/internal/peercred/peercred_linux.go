//go:build linux

package peercred

import (
	"fmt"
	"net"
	"syscall"
)

func peerUID(uc *net.UnixConn) (uint32, error) {
	raw, err := uc.SyscallConn()
	if err != nil {
		return 0, fmt.Errorf("peercred: syscall conn: %w", err)
	}
	var (
		ucred   *syscall.Ucred
		sockErr error
	)
	if err := raw.Control(func(fd uintptr) {
		ucred, sockErr = syscall.GetsockoptUcred(int(fd), syscall.SOL_SOCKET, syscall.SO_PEERCRED)
	}); err != nil {
		return 0, fmt.Errorf("peercred: control: %w", err)
	}
	if sockErr != nil {
		return 0, fmt.Errorf("peercred: getsockopt SO_PEERCRED: %w", sockErr)
	}
	return ucred.Uid, nil
}
