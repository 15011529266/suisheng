package main

import (
	"flag"
	"os"
	"path/filepath"

	"miniskydive/launcher"
)

func main() {
	phone := flag.Bool("phone", false, "Start SuiSheng targeting Android Phone over ADB")
	port := flag.Int("port", launcher.DefaultPort, "Local SuiSheng brain port")
	flag.Parse()

	exePath, err := os.Executable()
	if err != nil {
		showWindowsError("Unable to locate SuiSheng executable path.")
		os.Exit(1)
	}
	rootDir := filepath.Dir(exePath)
	if err := launcher.LaunchApp(rootDir, *phone, *port); err != nil {
		showWindowsError("SuiSheng launch error:\n" + err.Error())
		os.Exit(1)
	}
}
