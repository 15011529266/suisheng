package launcher

import (
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// program makes an installed copy whose suisheng.py is `code`. It counts its starts in the file "starts".
func program(t *testing.T, code string) (Program, func() []string) {
	t.Helper()
	python := os.Getenv("MINISKYDIVE_TEST_PYTHON")
	if python == "" {
		for _, name := range []string{"python3", "python"} {
			if found, err := exec.LookPath(name); err == nil {
				python = found
				break
			}
		}
	}
	if python == "" {
		t.Skip("no Python")
	}
	root := t.TempDir()
	if err := os.MkdirAll(filepath.Join(root, "windows"), 0o755); err != nil {
		t.Fatal(err)
	}
	head := "import os, sys, time\nopen('starts', 'a').write(' '.join(sys.argv[1:]) + '|' + os.environ['SUISHENG_EXE'] + '\\n')\nn = len(open('starts').readlines())\n"
	if err := os.WriteFile(filepath.Join(root, "windows", "suisheng.py"), []byte(head+code), 0o644); err != nil {
		t.Fatal(err)
	}
	starts := func() []string {
		data, _ := os.ReadFile(filepath.Join(root, "starts"))
		return strings.Split(strings.TrimSpace(string(data)), "\n")
	}
	return Program{Root: root, Data: filepath.Join(root, "data"), Self: "me.exe", Args: []string{"--x"}, Python: python}, starts
}

func TestAProgramTheUserClosesStaysClosed(t *testing.T) {
	p, starts := program(t, "sys.exit(0)")
	if err := p.Run(); err != nil {
		t.Fatal(err)
	}
	if got := starts(); len(got) != 1 || got[0] != "--x|me.exe" {
		t.Fatalf("starts: %q", got)
	}
}

func TestAfterACrashItOpensOnceMore(t *testing.T) {
	p, starts := program(t, "print('Trouble: disk on fire'); sys.exit(70 if n == 1 else 0)")
	if err := p.Run(); err != nil {
		t.Fatal(err)
	}
	if got := starts(); len(got) != 2 || !strings.HasPrefix(got[1], "--after-restart --after-trouble|") {
		t.Fatalf("starts: %q", got)
	}
	note, _ := os.ReadFile(filepath.Join(p.Data, "logs", "crash.log"))
	if !strings.Contains(string(note), "code 70") || !strings.Contains(string(note), "disk on fire") {
		t.Fatalf("crash.log: %s", note)
	}
}

func TestASecondCrashInARowIsReported(t *testing.T) {
	p, starts := program(t, "print('first line'); print('Trouble: disk on fire'); sys.exit(70)")
	err := p.Run()
	if err == nil || !strings.Contains(err.Error(), "disk on fire") || strings.Contains(err.Error(), "first line") {
		t.Fatalf("message: %v", err)
	}
	if got := starts(); len(got) != 2 {
		t.Fatalf("starts: %q", got)
	}
}

func TestCrashesFarApartEachGetANewStart(t *testing.T) {
	p, starts := program(t, "time.sleep(0.05); sys.exit(70 if n < 4 else 0)")
	p.Calm = time.Millisecond
	if err := p.Run(); err != nil {
		t.Fatal(err)
	}
	if got := starts(); len(got) != 4 {
		t.Fatalf("starts: %q", got)
	}
}

func TestAProgramThatCannotStartSaysWhy(t *testing.T) {
	p, starts := program(t, "import no_such_part")
	err := p.Run()
	if err == nil || !strings.Contains(err.Error(), "no_such_part") {
		t.Fatalf("message: %v", err)
	}
	if got := starts(); len(got) != 1 {
		t.Fatalf("starts: %q", got)
	}
}

func TestMissingFilesAreNamed(t *testing.T) {
	err := Program{Root: t.TempDir(), Data: t.TempDir()}.Run()
	if err == nil || !strings.Contains(err.Error(), "pythonw.exe") {
		t.Fatalf("message: %v", err)
	}
}
