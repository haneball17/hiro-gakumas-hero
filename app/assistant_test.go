package main

import (
	"context"
	"encoding/json"
	"errors"
	"os"
	"path/filepath"
	"runtime"
	"strings"
	"testing"

	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

type memKeys map[string]string

func (m memKeys) Get(name string) (string, error) {
	v, ok := m[name]
	if !ok {
		return "", errNoKey
	}
	return v, nil
}
func (m memKeys) Set(name, v string) error { m[name] = v; return nil }
func (m memKeys) Delete(name string) error { delete(m, name); return nil }

func TestSettingsRoundTripKeepsKeyOutOfTheFile(t *testing.T) {
	home := t.TempDir()
	keys := memKeys{}
	a := &Assistant{Home: home, Keys: keys, Hiro: &Hiro{}}
	if s := a.Settings(); s.Provider != "deepseek" || s.HasKey {
		t.Fatalf("fresh settings %+v", s)
	}
	if err := a.Save(Settings{Provider: "deepseek", Model: "deepseek-v4-pro", WizardDone: true}, "sk-secret-123"); err != nil {
		t.Fatal(err)
	}
	s := a.Settings()
	if s.Provider != "deepseek" || !s.HasKey || s.Model != "deepseek-v4-pro" || !s.WizardDone {
		t.Fatalf("settings %+v", s)
	}
	raw, _ := os.ReadFile(filepath.Join(home, "settings.json"))
	if strings.Contains(string(raw), "sk-secret") {
		t.Fatal("key leaked into settings.json")
	}
	b, _ := json.Marshal(s)
	if strings.Contains(string(b), "sk-secret") {
		t.Fatal("key leaked to the page")
	}
	// 空 key：不改已存的
	_ = a.Save(Settings{Provider: "deepseek", Model: "deepseek-v4-pro"}, "")
	if keys["deepseek-api-key"] != "sk-secret-123" {
		t.Fatal("empty key must not erase")
	}
}

func TestAskWithoutProviderExplains(t *testing.T) {
	a := &Assistant{Home: t.TempDir(), Keys: memKeys{}, Hiro: &Hiro{}}
	_, err := a.Ask(context.Background(), nil, "hi")
	if err == nil || !strings.Contains(err.Error(), "设置") {
		t.Fatalf("err %v", err)
	}
}

func TestCLIAgentIsReadOnlyAndActionsBecomeConfirmCards(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("假 CLI 使用 POSIX sh 脚本")
	}
	dir := t.TempDir()
	calls := filepath.Join(dir, "calls")
	hiro := filepath.Join(dir, "hiro")
	_ = os.WriteFile(hiro, []byte(`#!/bin/sh
echo "$*" >> "`+calls+`"
case "$1 $2" in
  "run start") echo '{"ok":true,"data":{"pending":{"id":"p7","command":"run start","summary":"领日常奖励","expires_at":1}}}'; exit 3 ;;
  "run status") echo '{"ok":true,"data":{"current":null,"recent":[]}}' ;;
esac
`), 0o755)
	// 假的 claude：记下参数和沙箱环境变量，回答里请求一个开局、一个不允许的确认
	argsFile := filepath.Join(dir, "args")
	agentBin := filepath.Join(dir, "claude")
	script := strings.ReplaceAll(`#!/bin/sh
for a in "$@"; do echo "$a"; done > ARGS
echo "sandbox=$HIRO_AGENT_SANDBOX" >> ARGS
echo '好的，给你出确认卡。'
echo 'HIRO_ACTION: run start daily'
echo 'HIRO_ACTION: confirm p7'
`, "ARGS", argsFile)
	_ = os.WriteFile(agentBin, []byte(script), 0o755)
	c := CLIAgent{Kind: "claude", Bin: agentBin, Hiro: &Hiro{Command: []string{hiro}}, Home: dir}
	r, err := c.Ask(context.Background(), nil, "帮我领日常")
	if err != nil {
		t.Fatal(err)
	}
	if r.Text != "好的，给你出确认卡。" {
		t.Fatalf("text %q", r.Text)
	}
	if len(r.Cards) != 1 || r.Cards[0]["type"] != "confirm" {
		t.Fatalf("cards %+v", r.Cards)
	}
	b, _ := os.ReadFile(calls)
	if strings.Contains(string(b), "confirm") || !strings.Contains(string(b), "run start daily") {
		t.Fatalf("hiro calls %q", b)
	}
	a, _ := os.ReadFile(argsFile)
	args := string(a)
	if strings.Contains(args, "Bash(hiro:*)") || !strings.Contains(args, "Bash(hiro info:*)") || !strings.Contains(args, "sandbox=1") {
		t.Fatalf("claude args %q", args)
	}
	for _, deny := range []string{"Bash(hiro confirm:*)", "Bash(hiro secret:*)", "Bash(hiro run start:*)"} {
		if !strings.Contains(args, deny) {
			t.Fatalf("missing deny %s in %q", deny, args)
		}
	}
}

func TestCodexRunsReadOnly(t *testing.T) {
	argv := CLIAgent{Kind: "codex", Bin: "codex", Home: "/h"}.argv("p", "/h/last.txt")
	j := strings.Join(argv, " ")
	if !strings.Contains(j, "-s read-only") || strings.Contains(j, "workspace-write") || strings.Contains(j, "network_access") {
		t.Fatalf("codex argv %v", argv)
	}
}

func TestThreadsStoreRejectsBadIDs(t *testing.T) {
	ts := &Threads{Home: t.TempDir()}
	if err := ts.Save("t-1", json.RawMessage(`{"id":"t-1","messages":[]}`)); err != nil {
		t.Fatal(err)
	}
	if err := ts.Save("../x", json.RawMessage(`{}`)); err == nil {
		t.Fatal("bad id accepted")
	}
	list := ts.List()
	if len(list) != 1 {
		t.Fatalf("list %v", list)
	}
	_ = ts.Delete("t-1")
	if len(ts.List()) != 0 {
		t.Fatal("not deleted")
	}
}

// 设计 2026-12-04「两种模式」：关掉通用助手时对话不调模型（不查工具、不连网），直接说清楚去哪打开
func TestAssistantOffSkipsModel(t *testing.T) {
	a := &Assistant{Home: t.TempDir(), Keys: memKeys{}, Hiro: &Hiro{}}
	_ = a.Save(Settings{Provider: "deepseek", AssistantOff: true}, "sk-abc")
	_, err := a.Ask(context.Background(), nil, "hi")
	var ue *plugin.UserError
	if !errors.As(err, &ue) || !strings.Contains(ue.Message, "通用助手已关闭") || !strings.Contains(ue.Hint, "设置 → AI 模型") {
		t.Fatalf("关掉通用助手后应直接说明：%v", err)
	}
	_ = a.Save(Settings{Provider: "claude", AssistantOff: true}, "")
	if _, err := a.Ask(context.Background(), nil, "hi"); err == nil || !strings.Contains(err.Error(), "通用助手已关闭") {
		t.Fatalf("命令行类也一样：%v", err)
	}
}

// 设计 2026-12-04「两类模型怎么接」：命令行类模型也能用新的只读命令、读 skill、看 job frame 写出的图片文件
func TestCLIAgentGetsAgentDocsAndNewTools(t *testing.T) {
	home := t.TempDir()
	c := CLIAgent{Kind: "claude", Bin: "/bin/claude", Home: home}
	argv := strings.Join(c.argv("hi", ""), "\n")
	for _, s := range []string{"Bash(hiro job:*)", "Bash(hiro doctor:*)", "Bash(hiro settings show)", "Bash(hiro skill:*)", "Bash(hiro report bundle:*)",
		"应用内 agent 指引", "- diagnose-job：", filepath.Join(home, "agent", "skills")} {
		if !strings.Contains(argv, s) {
			t.Errorf("claude 参数里没有 %q", s)
		}
	}
	cx := strings.Join(CLIAgent{Kind: "codex", Bin: "/bin/codex", Home: home}.argv("hi", "/tmp/x"), "\n")
	if !strings.Contains(cx, "应用内 agent 指引") || !strings.Contains(cx, "job frame") {
		t.Errorf("codex 提示里没有 agent 指引或看图说明")
	}
}

// 终审 M1：ErrAssistantOff 带「前往设置」按钮
func TestErrAssistantOffOffersSettings(t *testing.T) {
	var ue *plugin.UserError
	if !errors.As(ErrAssistantOff, &ue) || len(ue.Actions) == 0 || ue.Actions[len(ue.Actions)-1] != plugin.ActionSettings {
		t.Fatalf("ErrAssistantOff 应是带「前往设置」的 UserError：%#v", ErrAssistantOff)
	}
}

// 设计 2026-12-04「看截图」：设置里关了「出错分析附截图」，交给模型的 agent 不附图
func TestAssistantPassesImagesOff(t *testing.T) {
	a := &Assistant{Home: t.TempDir(), Keys: memKeys{}, Hiro: &Hiro{}}
	_ = a.Save(Settings{Provider: "deepseek", ErrorShotsToModelOff: true}, "sk-abc")
	if !a.imagesOff() {
		t.Fatal("关了附截图，agent 应不附图")
	}
	_ = a.Save(Settings{Provider: "deepseek"}, "")
	if a.imagesOff() {
		t.Fatal("缺省附截图")
	}
}

// 终审 I2：关了「出错分析附截图」，命令行类模型也别去打开画面文件
func TestCLIAgentImagesOff(t *testing.T) {
	home := t.TempDir()
	on := strings.Join(CLIAgent{Kind: "claude", Bin: "/bin/claude", Home: home}.argv("hi", ""), "\n")
	off := strings.Join(CLIAgent{Kind: "claude", Bin: "/bin/claude", Home: home, ImagesOff: true}.argv("hi", ""), "\n")
	if !strings.Contains(on, "直接打开看出错时的游戏画面") || strings.Contains(off, "直接打开看出错时的游戏画面") || !strings.Contains(off, "不要打开") {
		t.Fatalf("关了附截图时提示里应改成不要打开画面文件")
	}
}

// CodeRabbit #375：出错自动分析和玩家自己的对话可能同时问 Codex，每一轮要有自己的回答文件，不能读到别的轮的回答
func TestCodexEachTurnOwnOutputFile(t *testing.T) {
	if runtime.GOOS == "windows" {
		t.Skip("用 sh 脚本冒充 codex")
	}
	dir := t.TempDir()
	log := filepath.Join(dir, "paths.log")
	bin := filepath.Join(dir, "codex")
	script := `#!/bin/sh
prev=""; out=""; last=""
for a in "$@"; do [ "$prev" = "--output-last-message" ] && out="$a"; prev="$a"; last="$a"; done
echo "$out" >> ` + log + `
case "$last" in *ALPHA*) echo "回答ALPHA" > "$out";; *) echo "回答BETA" > "$out";; esac
`
	_ = os.WriteFile(bin, []byte(script), 0o755)
	c := CLIAgent{Kind: "codex", Bin: bin, Hiro: &Hiro{Command: []string{"true"}}, Home: dir, Extra: "上下文"}
	a, err1 := c.Ask(context.Background(), nil, "ALPHA")
	b, err2 := c.Ask(context.Background(), nil, "BETA")
	if err1 != nil || err2 != nil || a.Text != "回答ALPHA" || b.Text != "回答BETA" {
		t.Fatalf("回答对不上：%q %q %v %v", a.Text, b.Text, err1, err2)
	}
	raw, _ := os.ReadFile(log)
	paths := strings.Fields(string(raw))
	if len(paths) != 2 || paths[0] == paths[1] {
		t.Fatalf("两轮应各用一个回答文件：%q", paths)
	}
	for _, p := range paths {
		if _, err := os.Stat(p); err == nil {
			t.Errorf("用完的回答文件应删掉：%s", p)
		}
	}
}

// 终审 2 M3（升 Important）：没人在场的出错自动分析只给查询类工具，不能直接停 / 暂停 / 接管任务、往剪贴板放密码、改编成号、下载资料库；
// 要动游戏的（act）照样出确认卡等玩家点
func TestDiagnosisToolsOnlyReadAndConfirmable(t *testing.T) {
	var in []ToolSpec
	for _, n := range []struct{ name, risk string }{
		{"job show", "read"}, {"job frame", "read"}, {"job advise", "read"}, {"doctor", "read"}, {"settings show", "read"},
		{"skill read", "read"}, {"info memories", "read"}, {"plan show", "read"}, {"run status", "read"}, {"run events", "read"},
		{"run start", "act"},
		{"run stop", "read"}, {"run pause", "read"}, {"run resume", "read"}, {"run takeover", "read"},
		{"secret copy", "read"}, {"plan set-slots", "read"}, {"catalog sync", "read"},
	} {
		in = append(in, ToolSpec{Name: n.name, Risk: n.risk})
	}
	got := map[string]bool{}
	for _, t := range diagnosisTools(in) {
		got[t.Name] = true
	}
	for _, keep := range []string{"job show", "job frame", "job advise", "doctor", "settings show", "skill read", "info memories", "plan show", "run status", "run events", "run start"} {
		if !got[keep] {
			t.Errorf("自动分析应能用 %s", keep)
		}
	}
	for _, drop := range []string{"run stop", "run pause", "run resume", "run takeover", "secret copy", "plan set-slots", "catalog sync"} {
		if got[drop] {
			t.Errorf("自动分析不该能直接调 %s", drop)
		}
	}
}
