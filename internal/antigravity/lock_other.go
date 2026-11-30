//go:build !linux

package antigravity

import "errors"

func acquireImportLock(store string) (func(), error) {
	return nil, errors.New("importer serialization is currently implemented only on certified Linux targets")
}
