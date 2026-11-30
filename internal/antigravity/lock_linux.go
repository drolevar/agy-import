//go:build linux

package antigravity

import (
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"syscall"
)

func acquireImportLock(store string) (func(), error) {
	if err := os.MkdirAll(store, 0o755); err != nil {
		return nil, err
	}
	file, err := os.OpenFile(filepath.Join(store, ".agy-import.lock"), os.O_CREATE|os.O_RDWR, 0o644)
	if err != nil {
		return nil, err
	}
	if err := syscall.Flock(int(file.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		file.Close()
		if errors.Is(err, syscall.EWOULDBLOCK) || errors.Is(err, syscall.EAGAIN) {
			return nil, fmt.Errorf("another agy-import operation already holds the destination-store lock")
		}
		return nil, err
	}
	return func() {
		_ = syscall.Flock(int(file.Fd()), syscall.LOCK_UN)
		_ = file.Close()
	}, nil
}
