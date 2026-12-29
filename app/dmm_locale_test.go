package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	"github.com/matto49/hiro-gakumas-hero/app/plugins/settings"
)

func TestDmmLocaleRoundtripLegacyAndValidation(t *testing.T) {
	home := t.TempDir()
	a := &Assistant{Home: home, Keys: memKeys{}, Hiro: &Hiro{}}

	// Legacy settings without dmm_locale -> treated as ja
	if err := os.WriteFile(filepath.Join(home, "settings.json"), []byte(`{"provider":"none"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	s := a.Settings()
	norm, err := NormalizeDmmLocale(s.DmmLocale)
	if err != nil || norm != "ja" {
		t.Fatalf("legacy empty dmm_locale 应归一化为 ja，got=%q err=%v", norm, err)
	}

	// Valid zh-CN roundtrip
	if err := a.Save(Settings{Provider: "none", DmmLocale: "zh-CN"}, ""); err != nil {
		t.Fatalf("保存 zh-CN 失败：%v", err)
	}
	if got := a.Settings().DmmLocale; got != "zh-CN" {
		t.Fatalf("读回 DmmLocale 失败：got=%q", got)
	}

	// Invalid locale rejected
	for _, bad := range []string{"zh-TW", "en-US", "jp"} {
		if err := a.Save(Settings{Provider: "none", DmmLocale: bad}, ""); err == nil {
			t.Fatalf("非法 dmm_locale=%q 应被拒绝", bad)
		}
	}

	// Invalid JSON falls back safely without panic
	if err := os.WriteFile(filepath.Join(home, "settings.json"), []byte(`{broken`), 0o600); err != nil {
		t.Fatal(err)
	}
	_ = a.Settings()
}

func TestJobEnvDmmLocalePrecedenceAndInvalidPassthrough(t *testing.T) {
	home := t.TempDir()
	a := &Assistant{Home: home, Keys: memKeys{}, Hiro: &Hiro{}}
	_ = a.Save(Settings{Provider: "none", DmmLocale: "zh-CN"}, "")

	// Unset env -> follows desktop setting zh-CN
	t.Setenv("HIRO_DMM_LOCALE", "")
	if m := envMap(a.jobEnv()); m["HIRO_DMM_LOCALE"] != "zh-CN" {
		t.Fatalf("未设环境变量时应使用桌面设置 zh-CN，got=%v", m)
	}

	// Explicit env ja overrides desktop setting zh-CN
	t.Setenv("HIRO_DMM_LOCALE", "ja")
	if m := envMap(a.jobEnv()); m["HIRO_DMM_LOCALE"] != "ja" {
		t.Fatalf("显式环境变量 ja 应覆盖桌面设置，got=%v", m)
	}

	// Invalid explicit env is NOT silently downgraded to ja
	t.Setenv("HIRO_DMM_LOCALE", "zh-TW")
	if m := envMap(a.jobEnv()); m["HIRO_DMM_LOCALE"] != "zh-TW" {
		t.Fatalf("非法环境变量不应静默降级为 ja，got=%v", m)
	}

	// Invalid value written directly to settings.json is also not silently downgraded
	t.Setenv("HIRO_DMM_LOCALE", "")
	raw, _ := json.Marshal(map[string]any{"provider": "none", "dmm_locale": "en-US"})
	if err := os.WriteFile(filepath.Join(home, "settings.json"), raw, 0o600); err != nil {
		t.Fatal(err)
	}
	if m := envMap(a.jobEnv()); m["HIRO_DMM_LOCALE"] != "en-US" {
		t.Fatalf("settings.json 非法值不应静默降级为 ja，got=%v", m)
	}
}

func TestBootstrapAndUpgradePropagateDmmLocaleWithEnvPrecedence(t *testing.T) {
	home := t.TempDir()
	if err := os.WriteFile(filepath.Join(home, "settings.json"), []byte(`{"dmm_locale":"zh-CN","dmm_game_dir":"D:\\games\\gakumas"}`), 0o600); err != nil {
		t.Fatal(err)
	}
	t.Setenv("HIRO_DMM_LOCALE", "")
	step := dmmComponentStep(BootEnv{Home: home, GOOS: "windows", DmmGameDir: `D:\games\gakumas`}, "python.exe")
	if !hasEnvPrefix(step.Env, "HIRO_DMM_LOCALE=zh-CN") {
		t.Fatalf("bootstrap step 应透传 HIRO_DMM_LOCALE=zh-CN，got=%v", step.Env)
	}
	_, upEnv, _ := recoverDmmComponentsSpec(home, "python.exe")
	if !strings.Contains(strings.Join(upEnv, "\n"), "HIRO_DMM_LOCALE=zh-CN") {
		t.Fatalf("upgrade recover 应透传 HIRO_DMM_LOCALE=zh-CN，got=%v", upEnv)
	}

	// Explicit env wins over settings.json
	t.Setenv("HIRO_DMM_LOCALE", "ja")
	if got := readDmmLocale(home); got != "ja" {
		t.Fatalf("显式 HIRO_DMM_LOCALE=ja 应优先于 settings.json，got=%q", got)
	}
	step2 := dmmComponentStep(BootEnv{Home: home, GOOS: "windows"}, "python.exe")
	if !hasEnvPrefix(step2.Env, "HIRO_DMM_LOCALE=ja") {
		t.Fatalf("bootstrap step 应遵循显式 HIRO_DMM_LOCALE=ja，got=%v", step2.Env)
	}
}

func TestDecodeDmmComponentStatusUnknownStageFailsClosed(t *testing.T) {
	raw := []byte(`{"schema_version":1,"ok":true,"action":"status","status":"committed","phase":"committed","stage":"alien_stage","tasks_allowed":true,"recovery_required":false}`)
	st, err := decodeDmmComponentStatus(raw, nil)
	if err != nil {
		t.Fatalf("unexpected err: %v", err)
	}
	if st.OK || st.TasksAllowed || !st.RecoveryRequired || st.Stage != "manual_required" || st.StageLabel != "需要人工接管" {
		t.Fatalf("未知 stage 必须 fail-closed 到需要人工接管，got=%+v", st)
	}

	// Valid stage preserves label
	okRaw := []byte(`{"schema_version":1,"ok":true,"action":"status","status":"pending_verify","phase":"pending_verify","stage":"screen_unverified","stage_label":"画面未核对","tasks_allowed":false,"recovery_required":true}`)
	stOK, err := decodeDmmComponentStatus(okRaw, nil)
	if err != nil {
		t.Fatalf("unexpected err: %v", err)
	}
	if stOK.Stage != "screen_unverified" || stOK.StageLabel != "画面未核对" || stOK.TasksAllowed {
		t.Fatalf("合法 stage 解析失败，got=%+v", stOK)
	}

	// Helper label check for unknown stage
	if lbl := settings.DmmStageLabel(&settings.DmmComponentStatus{Stage: "unknown_x"}); lbl != "需要人工接管" {
		t.Fatalf("未知阶段标签应为「需要人工接管」，got=%q", lbl)
	}
}

func TestReadDmmLocaleCheckedCorruptSettingsFailsClosed(t *testing.T) {
	home := t.TempDir()
	t.Setenv("HIRO_DMM_LOCALE", "")

	// Missing settings.json -> ("", nil)
	if loc, err := readDmmLocaleChecked(home); err != nil || loc != "" {
		t.Fatalf("缺失 settings.json 应返回空且无错，got=(%q, %v)", loc, err)
	}

	// Corrupt settings.json -> explicit error
	if err := os.WriteFile(filepath.Join(home, "settings.json"), []byte(`{broken`), 0o600); err != nil {
		t.Fatal(err)
	}
	if _, err := readDmmLocaleChecked(home); err == nil {
		t.Fatal("损坏的 settings.json 必须返回显式错误，不能静默回退到 ja")
	}
	steps, cliErr := PlanBootstrap(BootEnv{
		Home:       home,
		GOOS:       "windows",
		DmmGameDir: `D:\games\gakumas`,
		Exists: func(p string) bool {
			return strings.HasSuffix(p, "python.exe") || strings.HasSuffix(p, installedMarker)
		},
	})
	if cliErr == nil || cliErr.Code != "settings_corrupt" || len(steps) != 0 {
		t.Fatalf("PlanBootstrap 遇损坏 settings.json 应返回 settings_corrupt 错误，got steps=%v err=%+v", steps, cliErr)
	}
}
