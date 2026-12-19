package main

import (
	"context"
	"encoding/json"
	"errors"
	"path/filepath"
	"testing"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/hiroapi"
	"github.com/matto49/hiro-gakumas-hero/app/shell"
)

func TestBuildAppShowsBuiltinPlugins(t *testing.T) {
	home := t.TempDir()
	ready := func(context.Context) bool { return true }
	call := func(_ context.Context, args []string) hiroapi.Result {
		return hiroapi.Result{OK: true, Data: json.RawMessage(`{}`)}
	}
	a := &Assistant{Home: home, Keys: fileKeys{Path: filepath.Join(home, "model-keys.json")}}
	_ = a.Save(Settings{Provider: "deepseek", WizardDone: true}, "")
	run := &shell.SyncRunner{}
	app := buildApp(appDeps{Home: home, Call: call, Assistant: a, Bootstrap: &Bootstrap{Home: home, Hiro: &Hiro{}}, Ready: ready, Run: run})
	tt := ui.NewTester(app.View, 1280, 800)
	run.Drain() // 环境检查在后台
	tt.Frame()
	// 11-26：缺省进页面模式（首页），「AI 助手」进原来的对话界面
	for _, s := range []string{"初星助手", "首页", "开局", "日常", "编成方案", "资料库", "运行状态", "插件", "设置", "AI 助手"} {
		if !tt.HasText(s) {
			t.Errorf("没有 %q：%q", s, tt.Texts())
		}
	}
	app.SetMode(shell.ModeChat)
	tt.Frame()
	for _, s := range []string{"新对话", "返回面板", "开局", "资料库"} {
		if !tt.HasText(s) {
			t.Errorf("对话界面没有 %q：%q", s, tt.Texts())
		}
	}
}

// C1：真 Agent 回来的卡片里 pending 是 *Pending 结构体，交给界面前要变成和存盘一样的 JSON 形状。
func TestAgentCardsBecomeJSONShape(t *testing.T) {
	cards := jsonCards([]map[string]any{
		{"type": "confirm", "pending": &Pending{ID: "p1", Command: "hiro run start hajime", Summary: "初", ExpiresAt: 4102444800}, "status": "waiting"},
		{"type": "error", "error": &CliError{Code: "x", Message: "坏了"}},
	})
	p, ok := cards[0]["pending"].(map[string]any)
	if !ok || p["id"] != "p1" || p["expires_at"].(float64) != 4102444800 {
		t.Fatalf("pending 形状 %#v", cards[0]["pending"])
	}
	if e, ok := cards[1]["error"].(map[string]any); !ok || e["message"] != "坏了" {
		t.Errorf("error 形状 %#v", cards[1]["error"])
	}
}

// I7：设置每帧都要问，读盘要有缓存，保存后立刻失效。
func TestSettingsCacheInvalidatesOnSave(t *testing.T) {
	home := t.TempDir()
	a := &Assistant{Home: home, Keys: fileKeys{Path: filepath.Join(home, "model-keys.json")}}
	c := &settingsCache{a: a}
	_ = c.Save(Settings{Provider: "deepseek", Model: "m1"}, "")
	if c.Get().Model != "m1" {
		t.Fatal("读不到")
	}
	_ = a.Save(Settings{Provider: "deepseek", Model: "外面改的"}, "") // 绕过缓存改盘：缓存期内还是旧的
	if c.Get().Model != "m1" {
		t.Error("缓存期内不该每次读盘")
	}
	_ = c.Save(Settings{Provider: "deepseek", Model: "m2"}, "")
	if c.Get().Model != "m2" {
		t.Error("保存后要立刻生效")
	}
}

func TestDecodeDmmComponentStatusReadsNestedLedgerAndFailClosed(t *testing.T) {
	raw := []byte(`{"ok":true,"action":"install","ledger":{"tx_id":"tx-1","status":"pending_verify","manifest_id":"m-cand"}}`)
	st, err := decodeDmmComponentStatus(raw, nil)
	if err != nil {
		t.Fatalf("unexpected err: %v", err)
	}
	if !st.OK || st.Status != "pending_verify" || st.ManifestID != "m-cand" || st.TasksAllowed || !st.RecoveryRequired {
		t.Fatalf("expected nested ledger pending_verify fail-closed, got %+v", st)
	}

	topRaw := []byte(`{"schema_version":1,"ok":true,"action":"status","status":"committed","phase":"committed","manifest_id":"m-top","tasks_allowed":true,"recovery_required":false}`)
	stTop, err := decodeDmmComponentStatus(topRaw, nil)
	if err != nil {
		t.Fatalf("unexpected err: %v", err)
	}
	if stTop.Status != "committed" || stTop.ManifestID != "m-top" || !stTop.TasksAllowed || stTop.RecoveryRequired {
		t.Fatalf("expected top-level status/manifest_id, got %+v", stTop)
	}

	// Unknown schema_version > 1 or unknown phase fails closed
	futureRaw := []byte(`{"schema_version":99,"ok":true,"action":"status","status":"committed","tasks_allowed":true}`)
	stFuture, err := decodeDmmComponentStatus(futureRaw, nil)
	if err != nil {
		t.Fatalf("unexpected err: %v", err)
	}
	if stFuture.OK || stFuture.TasksAllowed || !stFuture.RecoveryRequired {
		t.Fatalf("future schema must fail closed, got %+v", stFuture)
	}

	unknownPhase := []byte(`{"schema_version":1,"ok":true,"action":"status","status":"alien_phase","tasks_allowed":true}`)
	stAlien, err := decodeDmmComponentStatus(unknownPhase, nil)
	if err != nil {
		t.Fatalf("unexpected err: %v", err)
	}
	if stAlien.OK || stAlien.TasksAllowed || !stAlien.RecoveryRequired {
		t.Fatalf("unknown phase must fail closed, got %+v", stAlien)
	}

	// D-16: non-JSON stdout (even with cmdErr == nil) must fail closed and return non-nil error
	for _, badOut := range [][]byte{
		[]byte("UserWarning: foo\n{}"),
		[]byte(""),
		[]byte("null"),
		[]byte("[]"),
		[]byte("{broken"),
	} {
		for _, cmdErr := range []error{nil, errors.New("exit status 1")} {
			stBad, decErr := decodeDmmComponentStatus(badOut, cmdErr)
			if decErr == nil {
				t.Fatalf("expected error for non-JSON output %q (cmdErr=%v), got nil", string(badOut), cmdErr)
			}
			if stBad.OK || stBad.TasksAllowed || !stBad.RecoveryRequired || stBad.Status != "blocked_recovery" {
				t.Fatalf("non-JSON output %q must fail closed, got %+v", string(badOut), stBad)
			}
		}
	}

	// D-16: missing_capabilities from CombinationIncompatibleError is preserved
	incompatRaw := []byte(`{"schema_version":1,"ok":false,"action":"install","status":"unmanaged","phase":"unmanaged","tasks_allowed":true,"recovery_required":false,"missing_capabilities":["r2_exam_direct"],"error_type":"CombinationIncompatibleError","error":"incompatible"}`)
	stIncompat, err := decodeDmmComponentStatus(incompatRaw, errors.New("exit status 1"))
	if err != nil {
		t.Fatalf("unexpected err: %v", err)
	}
	if stIncompat.OK || stIncompat.TasksAllowed || !stIncompat.RecoveryRequired || len(stIncompat.MissingCapabilities) != 1 || stIncompat.MissingCapabilities[0] != "r2_exam_direct" {
		t.Fatalf("expected missing_capabilities preserved and fail-closed on cmdErr, got %+v", stIncompat)
	}
}

func TestDecodeDmmComponentStatusFailClosedOnNonZeroUnknownPhaseAndMissingStatus(t *testing.T) {
	cases := []struct {
		name       string
		raw        string
		cmdErr     error
		wantStatus string
		allowOK    bool
	}{
		{
			name:   "nonzero_cmd_err_overrides_ok_and_tasks_allowed",
			raw:    `{"schema_version":1,"ok":true,"status":"committed","phase":"committed","tasks_allowed":true,"recovery_required":false}`,
			cmdErr: errors.New("exit status 1"),
		},
		{
			name: "unknown_phase_even_when_status_committed",
			raw:  `{"schema_version":1,"ok":true,"status":"committed","phase":"alien_phase","tasks_allowed":true,"recovery_required":false}`,
		},
		{
			name: "unknown_status_even_when_phase_committed",
			raw:  `{"schema_version":1,"ok":true,"status":"alien_status","phase":"committed","tasks_allowed":true,"recovery_required":false}`,
		},
		{
			name: "mismatched_status_and_phase",
			raw:  `{"schema_version":1,"ok":true,"status":"committed","phase":"pending_verify","tasks_allowed":true,"recovery_required":false}`,
		},
		{
			name:       "missing_status_and_phase",
			raw:        `{"schema_version":1,"ok":true,"tasks_allowed":true}`,
			wantStatus: "blocked_recovery",
		},
		{
			name:    "unfinished_phase_claiming_tasks_allowed",
			raw:     `{"schema_version":1,"ok":true,"status":"pending_verify","phase":"pending_verify","tasks_allowed":true,"recovery_required":false}`,
			allowOK: true,
		},
		{
			name:       "negative_schema_version",
			raw:        `{"schema_version":-1,"ok":true,"status":"committed","phase":"committed","tasks_allowed":true,"recovery_required":false}`,
			wantStatus: "unknown_schema",
		},
		{
			name:       "missing_phase_with_committed_status",
			raw:        `{"schema_version":1,"ok":true,"status":"committed","tasks_allowed":true,"recovery_required":false}`,
			wantStatus: "blocked_recovery",
		},
		{
			name:       "missing_status_with_committed_phase",
			raw:        `{"schema_version":1,"ok":true,"phase":"committed","tasks_allowed":true,"recovery_required":false}`,
			wantStatus: "blocked_recovery",
		},
		{
			name: "ok_false_with_committed_and_tasks_allowed_true",
			raw:  `{"schema_version":1,"ok":false,"status":"committed","phase":"committed","tasks_allowed":true,"recovery_required":false}`,
		},
		{
			name: "missing_ok_field_with_committed_and_tasks_allowed",
			raw:  `{"schema_version":1,"status":"committed","phase":"committed","tasks_allowed":true}`,
		},
		{
			name: "pending_input_blocked_with_committed_and_tasks_allowed",
			raw:  `{"schema_version":1,"ok":true,"status":"committed","phase":"committed","pending_input_blocked":true,"tasks_allowed":true,"recovery_required":false}`,
		},
		{
			name: "blocked_recovery_claiming_ok_true",
			raw:  `{"schema_version":1,"ok":true,"status":"blocked_recovery","phase":"blocked_recovery","tasks_allowed":true,"recovery_required":false}`,
		},
		{
			name: "ledger_phase_mismatch_with_committed_top_level",
			raw:  `{"schema_version":1,"ok":true,"status":"committed","phase":"committed","tasks_allowed":true,"recovery_required":false,"ledger":{"status":"pending_verify","phase":"pending_verify"}}`,
		},
		{
			name: "ledger_unknown_status_with_committed_top_level",
			raw:  `{"schema_version":1,"ok":true,"status":"committed","phase":"committed","tasks_allowed":true,"recovery_required":false,"ledger":{"status":"alien_phase"}}`,
		},
		{
			name:       "malformed_ledger_string",
			raw:        `{"schema_version":1,"ok":true,"status":"committed","phase":"committed","tasks_allowed":true,"recovery_required":false,"ledger":"corrupt"}`,
			wantStatus: "blocked_recovery",
		},
		{
			name:       "malformed_ledger_field_type",
			raw:        `{"schema_version":1,"ok":true,"status":"committed","phase":"committed","tasks_allowed":true,"recovery_required":false,"ledger":{"status":123}}`,
			wantStatus: "blocked_recovery",
		},
		{
			name: "recovery_required_with_tasks_allowed_true",
			raw:  `{"schema_version":1,"ok":true,"status":"committed","phase":"committed","tasks_allowed":true,"recovery_required":true}`,
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			st, err := decodeDmmComponentStatus([]byte(tc.raw), tc.cmdErr)
			if err != nil {
				t.Fatalf("expected structured fail-closed status without decode err, got err=%v", err)
			}
			if (!tc.allowOK && st.OK) || st.TasksAllowed || !st.RecoveryRequired {
				t.Fatalf("expected fail-closed status (allowOK=%v), got %+v", tc.allowOK, st)
			}
			if tc.wantStatus != "" && st.Status != tc.wantStatus {
				t.Fatalf("expected status=%q, got %+v", tc.wantStatus, st)
			}
		})
	}
}
