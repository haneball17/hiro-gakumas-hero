// Package agentdocs 是应用内 agent 的常驻上下文（AGENTS.md）和按需读取的 skills（设计 2026-12-04「上下文：AGENTS.md + skills」）。
//
// 内容随程序打包（go:embed）。启动时 Sync 写一份到 HIRO_HOME/agent/：hiro skill read 和 Claude / Codex 命令行类模型都从那里读。
// 这些文件归程序管：每次都覆盖，不认识的旧 skill 删掉，玩家改了也会被盖回去。
package agentdocs

import (
	"embed"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strings"
)

//go:embed AGENTS.md skills
var files embed.FS

func normalizeLF(text string) string {
	return strings.ReplaceAll(text, "\r\n", "\n")
}

func agentsMD() string {
	b, _ := files.ReadFile("AGENTS.md")
	return normalizeLF(string(b))
}

// Skill 是一个 skill 的名字和一句话说明（SKILL.md 的 frontmatter）。
type Skill struct {
	Name, Description string
}

// Skills 是打包的全部 skill，按名字排序。
func Skills() []Skill {
	entries, _ := fs.ReadDir(files, "skills")
	var out []Skill
	for _, e := range entries {
		if !e.IsDir() {
			continue
		}
		b, err := files.ReadFile("skills/" + e.Name() + "/SKILL.md")
		if err != nil {
			continue
		}
		out = append(out, Skill{Name: e.Name(), Description: frontValue(string(b), "description")})
	}
	sort.Slice(out, func(i, j int) bool { return out[i].Name < out[j].Name })
	return out
}

func frontValue(text, key string) string {
	text = normalizeLF(text)
	if !strings.HasPrefix(text, "---\n") {
		return ""
	}
	head, _, _ := strings.Cut(text[4:], "\n---")
	for _, line := range strings.Split(head, "\n") {
		if k, v, ok := strings.Cut(line, ":"); ok && strings.TrimSpace(k) == key {
			return strings.TrimSpace(v)
		}
	}
	return ""
}

// Prompt 是接在系统提示词后面的部分：AGENTS.md 全文 + skill 目录（只列名字和说明，全文要 agent 用 skill_read 读）。
func Prompt() string {
	var b strings.Builder
	b.WriteString(strings.TrimSpace(agentsMD()))
	b.WriteString("\n\n## 可读的 skill（用 skill_read 读全文）\n\n")
	for _, s := range Skills() {
		b.WriteString("- " + s.Name + "：" + s.Description + "\n")
	}
	return b.String()
}

// Sync 把 AGENTS.md 和 skills 写到 home/agent/（覆盖；删掉不认识的旧 skill 目录）。
func Sync(home string) error {
	root := filepath.Join(home, "agent")
	if err := os.MkdirAll(filepath.Join(root, "skills"), 0o755); err != nil {
		return err
	}
	if err := os.WriteFile(filepath.Join(root, "AGENTS.md"), []byte(agentsMD()), 0o644); err != nil {
		return err
	}
	known := map[string]bool{}
	err := fs.WalkDir(files, "skills", func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel := strings.TrimPrefix(p, "skills/")
		if d.IsDir() {
			if p != "skills" && !strings.Contains(rel, "/") {
				known[rel] = true
			}
			return os.MkdirAll(filepath.Join(root, "skills", filepath.FromSlash(rel)), 0o755)
		}
		b, err := files.ReadFile(p)
		if err != nil {
			return err
		}
		return os.WriteFile(filepath.Join(root, "skills", filepath.FromSlash(rel)), []byte(normalizeLF(string(b))), 0o644)
	})
	if err != nil {
		return err
	}
	old, _ := os.ReadDir(filepath.Join(root, "skills"))
	for _, e := range old {
		if !known[e.Name()] {
			_ = os.RemoveAll(filepath.Join(root, "skills", e.Name()))
		}
	}
	return nil
}
