package extplugin

import (
	"strings"
	"testing"
)

func TestCompareVersions(t *testing.T) {
	for _, c := range []struct {
		a, b string
		want int
	}{
		{"1.2.3", "1.2.3", 0},
		{"v1.2.3", "1.2.3", 0},
		{"1.2.4", "1.2.3", 1},
		{"1.10.0", "1.9.9", 1},
		{"2.0.0", "10.0.0", -1},
		{"1.0.0-rc.1", "1.0.0", -1}, // 预发布小于正式版
		{"0.1.1-rc.10", "0.1.1-rc.9", 1},
		{"1.0.0-alpha", "1.0.0-alpha.1", -1},
		{"1.0.0-alpha.1", "1.0.0-alpha.beta", -1}, // 数字段比字母段小
		{"1.0.0-beta", "1.0.0-alpha", 1},
		{"1.0.0+build.5", "1.0.0", 0},
	} {
		got, ok := CompareVersions(c.a, c.b)
		if !ok || got != c.want {
			t.Errorf("CompareVersions(%q, %q) = %d,%v，要 %d", c.a, c.b, got, ok, c.want)
		}
	}
	for _, bad := range []string{"", "1.2", "1.2.x", "01.2.3", "1.2.3-", "1.2.3-a..b"} {
		if _, ok := CompareVersions(bad, "1.0.0"); ok {
			t.Errorf("%q 不该认得出", bad)
		}
	}
}

func TestCheckRequire(t *testing.T) {
	for _, c := range []struct {
		req, have string
		ok        bool
	}{
		{"", "0.1.0", true},
		{">=0.1.1", "", true}, // 开发构建
		{">=0.1.1", "0.1.1", true},
		{">=0.1.1", "0.2.0", true},
		{">=0.1.1", "0.1.1-rc.14", false},
		{">=0.1.1-rc.10", "0.1.1-rc.14", true},
		{">= 0.3.0", "0.2.9", false},
		{">=0.1.0, <0.3.0", "0.2.5", true},
		{">=0.1.0 <0.3.0", "0.3.0", false},
		{"0.2.0", "0.2.0", true},
		{"v0.2.0", "desktop-v0.2.0", true}, // 认不出的本机版本不拦
	} {
		err := checkRequire(c.req, c.have)
		if (err == nil) != c.ok {
			t.Errorf("checkRequire(%q, %q) = %v，要 ok=%v", c.req, c.have, err, c.ok)
		}
	}
	err := checkRequire(">=0.3.0", "0.2.0")
	if err == nil || err.Error() != "需要初星助手 ≥ 0.3.0，现在是 0.2.0" {
		t.Errorf("原因要写清楚：%v", err)
	}
	if err := checkRequire(">=abc", "0.2.0"); err == nil || !strings.Contains(err.Error(), "写法不对") {
		t.Errorf("写错的要求：%v", err)
	}
}

func TestManifestRequiresSyntaxChecked(t *testing.T) {
	dir := t.TempDir()
	writeManifest(t, dir, map[string]any{"id": "ok-1", "name": "x", "command": []string{"x"}, "requires": map[string]any{"hiro": ">=zz"}})
	if _, err := LoadManifest(dir); err == nil {
		t.Error("requires.hiro 写错了应报错")
	}
	writeManifest(t, dir, map[string]any{"id": "ok-1", "name": "x", "command": []string{"x"}, "requires": map[string]any{"hiro": ">=0.1.1"}})
	m, err := LoadManifest(dir)
	if err != nil || m.Requires.Hiro != ">=0.1.1" {
		t.Errorf("requires.hiro：%v %+v", err, m)
	}
}
