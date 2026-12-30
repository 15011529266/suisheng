package launcher

import (
	"bytes"
	"errors"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

// Exit codes of the program after which it is worth opening it again.
const (
	codeTrouble = 70 // an error that nothing caught, see main() in windows/suisheng.py
	codeAbort   = 3
	codeNative  = uint32(0x80000000) // crashes inside Windows or a library start here
)

// Program is one installed copy of SuiSheng.
type Program struct {
	Root   string   // the folder that holds python, windows, src and models
	Data   string   // %LOCALAPPDATA%\SuiSheng
	Self   string   // SuiSheng.exe, so that the program can open itself again
	Args   []string // passed on
	Python string   // empty: Root\python\pythonw.exe
	Calm   time.Duration
}

// Run opens the program, stays until it closes, and opens it once more after a crash.
// A second crash within Calm ends the attempts with an error for the user to read.
func (p Program) Run() error {
	python := p.Python
	if python == "" {
		python = filepath.Join(p.Root, "python", "pythonw.exe")
	}
	script := filepath.Join(p.Root, "windows", "suisheng.py")
	for _, need := range []string{python, script} {
		if !fileExists(need) {
			return fmt.Errorf("少了文件：%s\n\n请重新运行安装包。", need)
		}
	}
	calm := p.Calm
	if calm == 0 {
		calm = 10 * time.Minute
	}
	logs := filepath.Join(p.Data, "logs")
	_ = os.MkdirAll(logs, 0o755)
	startLog := filepath.Join(logs, "start.log")
	args := p.Args
	var last time.Time
	for {
		out, err := os.Create(startLog)
		if err != nil {
			out = nil
		}
		cmd := exec.Command(python, append([]string{"-E", "-s", "-X", "utf8", script}, args...)...)
		cmd.Dir = p.Root
		cmd.Env = append(os.Environ(), "SUISHENG_EXE="+p.Self)
		if out != nil {
			cmd.Stdout, cmd.Stderr = out, out
		}
		began := time.Now()
		err = cmd.Run()
		if out != nil {
			_ = out.Close()
		}
		if err == nil {
			return nil
		}
		var ended *exec.ExitError
		if !errors.As(err, &ended) {
			return fmt.Errorf("打不开随声：%v", err)
		}
		code := uint32(ended.ExitCode())
		lived := time.Since(began)
		p.note(logs, code, lived, startLog)
		again := code == codeTrouble || code == codeAbort || code >= codeNative
		if !again && lived > 15*time.Second {
			return nil // closed from outside, for example in the Task Manager
		}
		if !again || (!last.IsZero() && time.Since(last) < calm) {
			return p.problem(code, startLog, logs)
		}
		last = time.Now()
		args = []string{"--after-restart", "--after-trouble"}
	}
}

func (p Program) note(logs string, code uint32, lived time.Duration, startLog string) {
	f, err := os.OpenFile(filepath.Join(logs, "crash.log"), os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err != nil {
		return
	}
	defer f.Close()
	fmt.Fprintf(f, "\n%s closed with code %d (0x%08X) after %s\n", time.Now().Format("2006-01-02 15:04:05"), code, code, lived.Round(time.Second))
	if tail := ReadLogTail(startLog, 3000); tail != "" {
		fmt.Fprintln(f, tail)
	}
}

func (p Program) problem(code uint32, startLog, logs string) error {
	why := ""
	if tail := ReadLogTail(startLog, 600); tail != "" {
		lines := strings.Split(tail, "\n")
		why = "\n\n" + strings.TrimSpace(lines[len(lines)-1])
	}
	if code == 0xC0000135 {
		why = "\n\nWindows 缺少系统文件。请先安装更新，再重新运行安装包。"
	}
	return fmt.Errorf("随声出错关掉了（代码 0x%X）。%s\n\n日志在：%s", code, why, logs)
}

// DataDir is where settings and logs live.
func DataDir() string {
	if base := strings.TrimSpace(os.Getenv("LOCALAPPDATA")); base != "" {
		return filepath.Join(base, "SuiSheng")
	}
	home, _ := os.UserHomeDir()
	return filepath.Join(home, "AppData", "Local", "SuiSheng")
}

// Has reports whether args holds name.
func Has(args []string, name string) bool {
	for _, a := range args {
		if bytes.EqualFold([]byte(a), []byte(name)) {
			return true
		}
	}
	return false
}
