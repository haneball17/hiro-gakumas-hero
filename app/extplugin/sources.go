package extplugin

import (
	_ "embed"
	"encoding/json"
	"errors"
	"io/fs"
	"os"
	"path/filepath"
	"sort"
	"strings"
	"time"
)

// 渠道：stable 只看正式版，prerelease 连预发布一起看。
const (
	ChannelStable     = "stable"
	ChannelPrerelease = "prerelease"
)

// Source 是 HIRO_HOME/plugins/sources.json 里一个插件的来源（插件更新设计 §2）。
type Source struct {
	Type        string `json:"type"` // github / local
	Repo        string `json:"repo,omitempty"`
	Channel     string `json:"channel,omitempty"`
	Pinned      bool   `json:"pinned,omitempty"`
	Skip        string `json:"skip,omitempty"` // 跳过的版本（不再提示它）
	Release     string `json:"release,omitempty"`
	InstalledAt string `json:"installed_at,omitempty"`
	Path        string `json:"path,omitempty"`
	// PrevApproval 是上次更新前的同意记录：退回上一版时还原（新版本多要的权限不带回旧版本）。
	PrevApproval *Approval `json:"prev_approval,omitempty"`
}

// UpdateInfo 是检查到的一个新版本（记在 HIRO_HOME/plugins/updates.json）。
type UpdateInfo struct {
	Version    string `json:"version"`
	Tag        string `json:"tag"`
	Notes      string `json:"notes,omitempty"`
	URL        string `json:"url,omitempty"`
	Prerelease bool   `json:"prerelease,omitempty"`
	// Blocked 是不满足 requires.hiro 的原因（「需要初星助手 ≥ 0.3.0，现在是 0.2.0」）；满足为空。
	Blocked string `json:"blocked,omitempty"`
	// 权限变化：新增 / 去掉的游戏操作、新开的 AI 工具 / 对话上下文、换了启动命令 / 网页面板。
	AddActs    []string `json:"add_acts,omitempty"`
	DropActs   []string `json:"drop_acts,omitempty"`
	NewTools   bool     `json:"new_tools,omitempty"`
	NewContext bool     `json:"new_context,omitempty"`
	NewCommand bool     `json:"new_command,omitempty"`
	NewWeb     bool     `json:"new_web,omitempty"`
	// Reapprove 是更新后要重新同意才启用。
	Reapprove bool `json:"reapprove,omitempty"`
}

// updateState 是 updates.json：上次检查的时间、每个插件的新版本或检查出错的原因。
type updateState struct {
	CheckedAt time.Time             `json:"checked_at"`
	Plugins   map[string]UpdateInfo `json:"plugins"`
	Errors    map[string]string     `json:"errors,omitempty"`
}

// Official 是官方插件清单（仓库 plugins/official.json）的一项。
type Official struct {
	ID          string `json:"id"`
	Name        string `json:"name"`
	Repo        string `json:"repo"`
	Description string `json:"description"`
	Maintainer  string `json:"maintainer"`
}

//go:embed official.json
var officialJSON []byte

// OfficialURL 是官方插件清单在 main 上的地址（wire.go 给 Manager.OfficialURL；测试不连网）。
const OfficialURL = "https://raw.githubusercontent.com/matto49/hiro-gakumas-hero/main/plugins/official.json"

// parseOfficial 读官方清单，认不出的项丢掉。
func parseOfficial(b []byte) ([]Official, error) {
	var list []Official
	if err := json.Unmarshal(b, &list); err != nil {
		return nil, err
	}
	out := list[:0]
	for _, o := range list {
		repo, err := normalizeRepo(o.Repo)
		if err != nil || !idRe.MatchString(o.ID) || builtinIDs[o.ID] || strings.TrimSpace(o.Name) == "" {
			continue
		}
		o.Repo = repo
		out = append(out, o)
	}
	return out, nil
}

func (m *Manager) sourcesPath() string { return filepath.Join(m.dir(), "sources.json") }
func (m *Manager) updatesPath() string { return filepath.Join(m.dir(), "updates.json") }
func (m *Manager) backupDir() string   { return filepath.Join(m.dir(), ".backup") }
func (m *Manager) stagingDir() string  { return filepath.Join(m.dir(), ".staging") }

// dataDir 是插件自己的数据目录 HIRO_HOME/plugin-data/<id>（更新、回退都不动）。
func dataDir(home, id string) string { return filepath.Join(home, "plugin-data", id) }

func readJSON(path string, v any) {
	if b, err := os.ReadFile(path); err == nil {
		_ = json.Unmarshal(b, v)
	}
}

// writeJSON 先写临时文件再改名，写到一半断电也不会留下半份。
func writeJSON(path string, v any) error {
	if err := os.MkdirAll(filepath.Dir(path), 0o755); err != nil {
		return err
	}
	b, err := json.MarshalIndent(v, "", "  ")
	if err != nil {
		return err
	}
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, b, 0o600); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

func (m *Manager) saveSourcesLocked() error { return writeJSON(m.sourcesPath(), m.sources) }
func (m *Manager) saveUpdatesLocked() error { return writeJSON(m.updatesPath(), m.updates) }

// 包里的文件清单：装进插件目录时记一份，更新 / 回退时据此分出「运行时写出来的文件」。
const packageListFile = ".hiro-package.json"

func writePackageList(dir string) error {
	var files []string
	err := filepath.WalkDir(dir, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() || d.Type()&fs.ModeSymlink != 0 {
			return nil
		}
		rel, _ := filepath.Rel(dir, p)
		if rel = filepath.ToSlash(rel); rel != packageListFile {
			files = append(files, rel)
		}
		return nil
	})
	if err != nil {
		return err
	}
	sort.Strings(files)
	b, _ := json.Marshal(map[string]any{"files": files})
	return os.WriteFile(filepath.Join(dir, packageListFile), b, 0o644)
}

// readPackageList 是 dir 装进来时包里有哪些文件；没有记录（老的安装）时为 nil。
func readPackageList(dir string) map[string]bool {
	b, err := os.ReadFile(filepath.Join(dir, packageListFile))
	if err != nil {
		return nil
	}
	var v struct {
		Files []string `json:"files"`
	}
	if json.Unmarshal(b, &v) != nil {
		return nil
	}
	out := map[string]bool{}
	for _, f := range v.Files {
		out[f] = true
	}
	return out
}

// carryRuntime 把 from 里插件运行时写出来的文件（不是 from 那一版包里的、to 这一版包里也没有的）复制到 to，
// to 里同名的运行时文件被盖掉，包里的文件不动（插件更新设计 §6 第 4 步）。fromPkg 为 nil（老的安装没有记录）时，
// 旧目录里有、新包里没有的都算。
func carryRuntime(from, to string, fromPkg, toPkg map[string]bool) error {
	return filepath.WalkDir(from, func(p string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		rel, _ := filepath.Rel(from, p)
		rel = filepath.ToSlash(rel)
		if rel == "." {
			return nil
		}
		if d.Type()&fs.ModeSymlink != 0 || rel == packageListFile {
			return nil
		}
		if toPkg[rel] { // 新包里有的同名文件以新包为准
			if d.IsDir() {
				return filepath.SkipDir
			}
			return nil
		}
		target := filepath.Join(to, filepath.FromSlash(rel))
		if d.IsDir() {
			if st, err := os.Stat(target); err == nil && !st.IsDir() {
				return filepath.SkipDir
			}
			return os.MkdirAll(target, 0o755)
		}
		if fromPkg[rel] {
			return nil
		}
		if st, err := os.Stat(target); err == nil && st.IsDir() {
			return nil
		}
		return copyFile(p, target)
	})
}

func copyFile(src, dst string) error {
	info, err := os.Stat(src)
	if err != nil {
		return err
	}
	b, err := os.ReadFile(src)
	if err != nil {
		return err
	}
	if err := os.MkdirAll(filepath.Dir(dst), 0o755); err != nil {
		return err
	}
	return os.WriteFile(dst, b, info.Mode().Perm())
}

// findBackup 是 id 的备份目录和它的版本（.backup/<id>-<版本>）；没有为 ""。
func (m *Manager) findBackup(id string) (dir, version string) {
	entries, _ := os.ReadDir(m.backupDir())
	for _, en := range entries {
		v, ok := strings.CutPrefix(en.Name(), id+"-")
		if !en.IsDir() || !ok {
			continue
		}
		if _, ok := parseSemver(v); !ok {
			continue
		}
		dir := filepath.Join(m.backupDir(), en.Name())
		if man, err := LoadManifest(dir); err == nil && man.ID == id {
			return dir, v
		}
	}
	return "", ""
}

// removeBackups 删掉 id 的备份；staging 时连 .staging 下没装完的临时目录一起删。
func (m *Manager) removeBackups(id string, staging bool) error {
	var errs []error
	bases := []string{m.backupDir()}
	if staging {
		bases = append(bases, m.stagingDir())
	}
	for _, base := range bases {
		entries, _ := os.ReadDir(base)
		for _, en := range entries {
			if ownsName(en.Name(), id) {
				if err := os.RemoveAll(filepath.Join(base, en.Name())); err != nil {
					errs = append(errs, err)
				}
			}
		}
	}
	return errors.Join(errs...)
}

// ownsName 是 .backup / .staging 下的这一项是不是 id 的（「<id>-<版本>」，可带后缀 .rollback）；
// 只看前缀会把 demo 的当成 demo-x 的。
func ownsName(name, id string) bool {
	v, ok := strings.CutPrefix(name, id+"-")
	if !ok {
		return false
	}
	_, ok = parseSemver(strings.TrimSuffix(v, ".rollback"))
	return ok
}
