//go:build windows

package launcher

import (
	"syscall"
	"time"
	"unsafe"
)

var (
	kernel32   = syscall.NewLazyDLL("kernel32.dll")
	openEvent  = kernel32.NewProc("OpenEventW")
	setEvent   = kernel32.NewProc("SetEvent")
	openMutex  = kernel32.NewProc("OpenMutexW")
	makeMutex  = kernel32.NewProc("CreateMutexW")
	closeThing = kernel32.NewProc("CloseHandle")
)

const (
	eventModify  = 0x0002
	synchronize  = 0x00100000
	accessDenied = syscall.Errno(5)
)

// Signal tells the copy that is running to "Show" itself or to "Quit".
// locked: it runs with administrator rights and does not listen to this one.
func Signal(what string) (sent, locked bool) {
	name, _ := syscall.UTF16PtrFromString(`Local\SuiSheng.` + what)
	h, _, err := openEvent.Call(eventModify, 0, uintptr(unsafe.Pointer(name)))
	if h == 0 {
		return false, err == accessDenied
	}
	defer closeThing.Call(h)
	ok, _, _ := setEvent.Call(h)
	return ok != 0, false
}

// Hold marks SuiSheng.exe itself as open until this process ends. The program needs a moment before it
// makes its own mark, and while SuiSheng.exe runs its file cannot be replaced.
func Hold() {
	name, _ := syscall.UTF16PtrFromString(`Local\SuiSheng.Launcher`)
	makeMutex.Call(0, 0, uintptr(unsafe.Pointer(name)))
}

// Running reports whether a copy is open, or about to open.
func Running() bool {
	for _, what := range []string{"Running", "Launcher"} {
		name, _ := syscall.UTF16PtrFromString(`Local\SuiSheng.` + what)
		h, _, err := openMutex.Call(synchronize, 0, uintptr(unsafe.Pointer(name)))
		if h != 0 {
			closeThing.Call(h)
			return true
		}
		if err == accessDenied {
			return true
		}
	}
	return false
}

// Quit closes the copy that is running and waits until it is gone.
func Quit(patience time.Duration) bool {
	end := time.Now().Add(patience)
	for Running() {
		Signal("Quit")
		if time.Now().After(end) {
			return false
		}
		time.Sleep(100 * time.Millisecond)
	}
	return true
}
