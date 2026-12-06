package agentdocs

import (
	"os"
	"path/filepath"
	"strings"
	"testing"
	"unicode/utf8"
)

// 设计 2026-12-04「上下文」：AGENTS.md + 第一批 4 个 skill 随程序打包，启动时写到 HIRO_HOME/agent/，
// hiro skill read 和 Claude / Codex 命令行都从那里读
var firstSkills = []string{"diagnose-job", "environment", "library-and-plan", "report-issue"}

func TestSyncWritesAgentsAndSkills(t *testing.T) {
	home := t.TempDir()
	// 旧版本留下的文件被覆盖；不认识的旧 skill 删掉，免得 agent 读到过时的说明
	stale := filepath.Join(home, "agent", "skills", "old-one", "SKILL.md")
	_ = os.MkdirAll(filepath.Dir(stale), 0o755)
	_ = os.WriteFile(stale, []byte("旧的"), 0o644)
	if err := Sync(home); err != nil {
		t.Fatal(err)
	}
	b, err := os.ReadFile(filepath.Join(home, "agent", "AGENTS.md"))
	if err != nil || !strings.Contains(string(b), "初星助手") {
		t.Fatalf("AGENTS.md 没写出来：%v", err)
	}
	for _, s := range firstSkills {
		b, err := os.ReadFile(filepath.Join(home, "agent", "skills", s, "SKILL.md"))
		if err != nil || !strings.HasPrefix(string(b), "---\nname: "+s+"\ndescription: ") {
			t.Errorf("skill %s 没写出来或缺 frontmatter：%v", s, err)
		}
	}
	if _, err := os.Stat(stale); !os.IsNotExist(err) {
		t.Errorf("不认识的旧 skill 应删掉")
	}
}

func TestPromptHasAgentsAndSkillIndex(t *testing.T) {
	p := Prompt()
	if !strings.Contains(p, "初星助手") {
		t.Fatalf("系统提示里没有 AGENTS.md：%q", p[:min(200, len(p))])
	}
	for _, s := range firstSkills {
		if !strings.Contains(p, "- "+s+"：") {
			t.Errorf("系统提示里没列 skill %s", s)
		}
	}
	if strings.Contains(p, "先看 job show") && strings.Count(p, "---\nname:") > 0 {
		t.Errorf("系统提示只列 skill 名字和说明，不贴全文")
	}
}

func TestAgentsMdStaysShort(t *testing.T) {
	if n := utf8.RuneCountInString(agentsMD()); n > 4000 {
		t.Fatalf("AGENTS.md 每次对话都带上，控制在 4000 字以内，现在 %d 字", n)
	}
}
