package main

import (
	"os"
	"path/filepath"
	"testing"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/settings"
)

func TestRuntimeInfoAndLocalSource(t *testing.T) {
	home := t.TempDir()
	src := filepath.Join(home, "src")
	if err := os.MkdirAll(src, 0o755); err != nil {
		t.Fatal(err)
	}
	if got := runtimeInfo(home)(); got.Source != "" {
		t.Errorf("没有 .hiro-source.json：%+v", got)
	}
	_ = os.WriteFile(filepath.Join(src, sourceInfoFile), []byte(`{"source":"local","ref":"feat_x","commit":"abc"}`), 0o644)
	if got := runtimeInfo(home)(); got.Source != "local" || got.Ref != "feat_x" || got.Commit != "abc" {
		t.Errorf("%+v", got)
	}
	if !sourceIsLocal(home) {
		t.Error("source=local 要认出来")
	}
	if _, _, behind := SourceBehind(home, "0.1.1-rc.15"); behind {
		t.Error("本机代码平时不提示「版本不一致」")
	}
}

func TestRuntimeUpgradeFlag(t *testing.T) {
	home := t.TempDir()
	take := takeRuntimeUpgrade(home)
	if take() {
		t.Fatal("没记过")
	}
	markRuntimeUpgrade(home)()
	if !take() || take() {
		t.Error("记一次只能取一次")
	}
}

// #224 评审第 1 条：设置经 convert（JSON 往返）不能丢「接收测试版」
func TestBetaUpdatesSurvivesSettingsRoundTrip(t *testing.T) {
	var m Settings
	convert(settings.Settings{BetaUpdates: true}, &m)
	var back settings.Settings
	convert(m, &back)
	if !back.BetaUpdates {
		t.Error("接收测试版经 convert 往返丢了")
	}
}

// #224 评审第 9 条：自定义 HIRO_HOME 时重启要带上它
func TestRelaunchCarriesHiroHome(t *testing.T) {
	t.Setenv("HIRO_HOME", "/x/home")
	if got := relaunchArgs(); len(got) != 1 || got[0] != "--hiro-home=/x/home" {
		t.Errorf("%v", got)
	}
	t.Setenv("HIRO_HOME", "")
	if got := relaunchArgs(); got != nil {
		t.Errorf("没设时不带：%v", got)
	}
}
