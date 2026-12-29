package main

import (
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"strings"
	"testing"
	"unicode/utf16"
)

// 数据目录可配置（设计稿 2026-12-07-data-dir-setting-design.md 2.1）：和 Python hiro.cli.home 同一套顺序。

func TestResolveHomeOrder(t *testing.T) {
	root := t.TempDir()
	sys := filepath.Join(root, "Roaming", "hiro-console")
	exe := filepath.Join(root, "D", "初星助手")
	moved := filepath.Join(root, "E", "data")
	if err := os.MkdirAll(moved, 0o755); err != nil {
		t.Fatal(err)
	}

	// 1. HIRO_HOME 最优先
	if got, fresh := resolveHome(homeEnv{Env: "/x", SysDir: sys, ExeDir: exe, GOOS: "windows"}); got != "/x" || fresh {
		t.Fatalf("env: %q %v", got, fresh)
	}
	// 4. 新装（系统目录没数据、没有指向文件）：Windows 放安装目录下 data，并要写指向文件
	if got, fresh := resolveHome(homeEnv{SysDir: sys, ExeDir: exe, GOOS: "windows"}); got != filepath.Join(exe, "data") || !fresh {
		t.Fatalf("fresh windows: %q %v", got, fresh)
	}
	// Mac / Linux 新装仍用系统目录（.app 里不能写数据）
	if got, fresh := resolveHome(homeEnv{SysDir: sys, ExeDir: exe, GOOS: "darwin"}); got != sys || fresh {
		t.Fatalf("fresh darwin: %q %v", got, fresh)
	}
	// 3. 老用户：系统目录里有数据就照旧用，不自动搬家
	if err := os.MkdirAll(sys, 0o755); err != nil {
		t.Fatal(err)
	}
	if err := writeHomePointer(sys, filepath.Join(root, "missing")); err != nil { // 指向不存在的目录：不算
		t.Fatal(err)
	}
	if err := os.WriteFile(filepath.Join(sys, "settings.json"), []byte("{}"), 0o644); err != nil {
		t.Fatal(err)
	}
	if got, fresh := resolveHome(homeEnv{SysDir: sys, ExeDir: exe, GOOS: "windows"}); got != sys || fresh {
		t.Fatalf("legacy: %q %v", got, fresh)
	}
	// 2. 指向文件（目标在）比老位置优先：设置里搬过家、旧目录没删
	if err := writeHomePointer(sys, moved); err != nil {
		t.Fatal(err)
	}
	if got, _ := resolveHome(homeEnv{SysDir: sys, ExeDir: exe, GOOS: "windows"}); got != moved {
		t.Fatalf("pointer: %q", got)
	}
}

func TestOnlyPointerFileIsNotData(t *testing.T) {
	root := t.TempDir()
	sys := filepath.Join(root, "hiro-console")
	if err := writeHomePointer(sys, filepath.Join(root, "gone")); err != nil {
		t.Fatal(err)
	}
	exe := filepath.Join(root, "app")
	if got, fresh := resolveHome(homeEnv{SysDir: sys, ExeDir: exe, GOOS: "windows"}); got != filepath.Join(exe, "data") || !fresh {
		t.Fatalf("got %q %v", got, fresh)
	}
}

func TestWriteHomePointerFormat(t *testing.T) {
	sys := filepath.Join(t.TempDir(), "hiro-console")
	if err := writeHomePointer(sys, `D:\Games\初星助手\data`); err != nil {
		t.Fatal(err)
	}
	raw, err := os.ReadFile(filepath.Join(sys, "location.json"))
	if err != nil {
		t.Fatal(err)
	}
	if strings.HasPrefix(string(raw), "\xef\xbb\xbf") {
		t.Fatal("有 BOM")
	}
	var v map[string]string
	if err := json.Unmarshal(raw, &v); err != nil {
		t.Fatal(err)
	}
	if v["home"] != "D:/Games/初星助手/data" {
		t.Fatalf("home %q：要正斜杠", v["home"])
	}
}

// 安装目录写不进（装在 Program Files 之类）：退回系统目录，不写指向文件。
func TestPickHomeFallsBackWhenInstallDirReadOnly(t *testing.T) {
	root := t.TempDir()
	sys := filepath.Join(root, "hiro-console")
	e := homeEnv{SysDir: sys, ExeDir: filepath.Join(root, "ro"), GOOS: "windows"}
	got := pickHome(e, func(string) error { return errors.New("拒绝访问") })
	if got != sys {
		t.Fatalf("got %q", got)
	}
	if _, err := os.Stat(filepath.Join(sys, "location.json")); err == nil {
		t.Fatal("不该写指向文件")
	}
	got = pickHome(e, func(p string) error { return os.MkdirAll(p, 0o755) })
	if got != filepath.Join(root, "ro", "data") {
		t.Fatalf("got %q", got)
	}
	if p, _ := readHomePointer(sys); p != filepath.ToSlash(got) && filepath.FromSlash(p) != got {
		t.Fatalf("pointer %q", p)
	}
}

// 卸载时保留数据（installer.nsh）写的指向文件是 UTF-16LE 带 BOM（NSIS 的 FileWrite 会转成本机 ANSI，中文会坏）。
func TestReadHomePointerUTF16(t *testing.T) {
	sys := t.TempDir()
	text := `{"home":"D:/Games/初星助手-数据"}`
	var b []byte
	b = append(b, 0xff, 0xfe)
	for _, r := range utf16Encode(text) {
		b = append(b, byte(r), byte(r>>8))
	}
	if err := os.WriteFile(filepath.Join(sys, "location.json"), b, 0o644); err != nil {
		t.Fatal(err)
	}
	if p, err := readHomePointer(sys); err != nil || p != "D:/Games/初星助手-数据" {
		t.Fatalf("%q %v", p, err)
	}
}

func utf16Encode(s string) []uint16 { return utf16.Encode([]rune(s)) }

// 终审 Important 5：指向的盘暂时没挂上（移动硬盘、网络盘）时不能当成新装、覆盖指向文件，下次插回来就找不到了。
func TestPointerOnMissingVolumeIsNotFresh(t *testing.T) {
	root := t.TempDir()
	sys := filepath.Join(root, "hiro-console")
	if err := writeHomePointer(sys, `E:\HiroData`); err != nil {
		t.Fatal(err)
	}
	e := homeEnv{SysDir: sys, ExeDir: filepath.Join(root, "app"), GOOS: "windows", VolumeOK: func(string) bool { return false }}
	if got, fresh := resolveHome(e); got != sys || fresh {
		t.Fatalf("盘不在：%q %v", got, fresh)
	}
	e.VolumeOK = func(string) bool { return true } // 盘在、目录没了（卸载时选了不保留）：按新装
	if got, fresh := resolveHome(e); got != filepath.Join(root, "app", "data") || !fresh {
		t.Fatalf("盘在：%q %v", got, fresh)
	}
}
