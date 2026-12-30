//go:build !windows

package launcher

import "time"

func Signal(string) (sent, locked bool) { return false, false }
func Running() bool                     { return false }
func Hold()                             {}
func Quit(time.Duration) bool           { return true }
