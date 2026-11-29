package main

import (
	"context"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"
)

// hiro data update 逐行出进度：Stream 边出边交给 onLine，最后一行当信封；调 hiro 时带上 HIRO_APP_VERSION（P2：比数据要求的最低版本）。
func TestStreamPassesLinesAndAppVersion(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("用 sh 脚本冒充 hiro")
	}
	dir := t.TempDir()
	p := filepath.Join(dir, "hiro")
	_ = os.WriteFile(p, []byte(`#!/bin/sh
echo '{"event":"progress","text":"下载 1/2 张表"}'
echo '{"event":"progress","text":"下载 2/2 张表"}'
echo "{\"ok\":true,\"data\":{\"updated\":true,\"ver\":\"$HIRO_APP_VERSION\",\"args\":\"$*\"}}"
`), 0o755)
	old := appVersion
	appVersion = func() string { return "0.1.1-rc.15" }
	defer func() { appVersion = old }()
	h := &Hiro{Command: []string{p}}
	var lines []string
	r := h.Stream(context.Background(), []string{"data", "update"}, func(l string) { lines = append(lines, l) })
	if !r.OK || !strings.Contains(string(r.Data), `"ver":"0.1.1-rc.15"`) || !strings.Contains(string(r.Data), `"args":"data update"`) {
		t.Fatalf("信封：%+v %s", r.Error, r.Data)
	}
	if len(lines) != 3 || !strings.Contains(lines[0], "下载 1/2 张表") {
		t.Errorf("每行都交给 onLine：%q", lines)
	}
	r = h.Call(context.Background(), []string{"data", "status"})
	if !strings.Contains(string(r.Data), `"ver":"0.1.1-rc.15"`) {
		t.Errorf("普通调用也带版本：%s", r.Data)
	}
}

func TestStreamFailureKeepsEnvelope(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("用 sh 脚本冒充 hiro")
	}
	dir := t.TempDir()
	p := filepath.Join(dir, "hiro")
	_ = os.WriteFile(p, []byte(`#!/bin/sh
echo '{"event":"progress","text":"下载 0/3 张表"}'
echo '{"ok":false,"error":{"code":"download","message":"哈希不对","hint":"检查网络后重试"}}'
exit 1
`), 0o755)
	r := (&Hiro{Command: []string{p}}).Stream(context.Background(), []string{"data", "update"}, nil)
	if r.OK || r.Exit != 1 || r.Error == nil || r.Error.Code != "download" {
		t.Fatalf("失败信封：%+v", r)
	}
	r = (&Hiro{Command: []string{filepath.Join(dir, "nope")}}).Stream(context.Background(), []string{"data", "update"}, nil)
	if r.Error == nil || r.Error.Code != "hiro_missing" {
		t.Errorf("找不到 hiro：%+v", r)
	}
}
