// SuiSheng.exe: opens the program with the Python that came with it.
//
//	SuiSheng.exe          open, or show the bar if it is open already
//	SuiSheng.exe --quit   close it; exit code 1 if it does not close
package main

import (
	"os"
	"path/filepath"
	"time"

	"miniskydive/launcher"
)

func main() {
	args := os.Args[1:]
	if launcher.Has(args, "--quit") {
		if !launcher.Quit(12 * time.Second) {
			os.Exit(1)
		}
		return
	}
	if !launcher.Has(args, "--after-restart") {
		sent, locked := launcher.Signal("Show")
		if sent {
			return
		}
		if locked {
			showWindowsError("随声已经以管理员身份打开了，在屏幕底部的悬浮条里。")
			return
		}
	}
	self, err := os.Executable()
	if err != nil {
		showWindowsError("找不到随声所在的文件夹：" + err.Error())
		os.Exit(1)
	}
	launcher.Hold()
	p := launcher.Program{Root: filepath.Dir(self), Data: launcher.DataDir(), Self: self, Args: args}
	if err := p.Run(); err != nil {
		showWindowsError(err.Error())
		os.Exit(1)
	}
}
