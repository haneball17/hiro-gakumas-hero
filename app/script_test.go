package main

import (
	"os/exec"
	"path/filepath"
	"runtime"
	"testing"
)

func scriptCommand(t *testing.T, script string) []string {
	t.Helper()
	if runtime.GOOS != "windows" {
		return []string{script}
	}
	sh, err := exec.LookPath("sh")
	if err != nil {
		t.Skip("需要 POSIX sh 才能运行脚本夹具")
	}
	return []string{sh, filepath.ToSlash(script)}
}
