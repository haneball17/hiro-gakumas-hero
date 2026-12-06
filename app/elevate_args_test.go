package main

import "testing"

func TestElevateParamsCarriesHiroHome(t *testing.T) {
	t.Setenv("HIRO_HOME", "")
	if got := elevateParams(); got != restartServiceFlag {
		t.Fatalf("没有自定义 HIRO_HOME 时只带 %s，得到 %q", restartServiceFlag, got)
	}
	t.Setenv("HIRO_HOME", `C:\Users\matto\hiro-explore\home`)
	if got, want := elevateParams(), `--hiro-home=C:\Users\matto\hiro-explore\home `+restartServiceFlag; got != want {
		t.Fatalf("got %q want %q", got, want)
	}
	t.Setenv("HIRO_HOME", `C:\Users\Some One\hiro home\`)
	if got, want := elevateParams(), `"--hiro-home=C:\Users\Some One\hiro home\\" `+restartServiceFlag; got != want {
		t.Fatalf("路径带空格要整体加引号、结尾反斜杠加倍：got %q want %q", got, want)
	}
}

func TestWindowsQuote(t *testing.T) {
	for in, want := range map[string]string{
		``:          `""`,
		`abc`:       `abc`,
		`a b`:       `"a b"`,
		`a"b`:       `"a\"b"`,
		`a\b c`:     `"a\b c"`,
		`a\\"b c`:   `"a\\\\\"b c"`,
		`C:\x y\`:   `"C:\x y\\"`,
		`no\space\`: `no\space\`,
	} {
		if got := windowsQuote(in); got != want {
			t.Errorf("windowsQuote(%q) = %q, want %q", in, got, want)
		}
	}
}

// N129：--restart-service 排在 --hiro-home 前面时，关旧服务那一步也得看到新的 HIRO_HOME（审查发现的顺序问题）。
func TestApplyLaunchArgsSetsHomeBeforeShutdown(t *testing.T) {
	for _, args := range [][]string{
		{restartServiceFlag, hiroHomeFlag + "/custom/home"},
		{hiroHomeFlag + "/custom/home", restartServiceFlag},
	} {
		t.Setenv("HIRO_HOME", "")
		var seen string
		calls := 0
		applyLaunchArgs(args, func() { calls++; seen = HiroHome() })
		if calls != 1 || seen != "/custom/home" {
			t.Errorf("args=%v：shutdown 调用 %d 次、看到 HiroHome()=%q，要 1 次且 /custom/home", args, calls, seen)
		}
	}
	t.Setenv("HIRO_HOME", "")
	applyLaunchArgs([]string{hiroHomeFlag + "/x"}, func() { t.Error("没有 --restart-service 不该关服务") })
}
