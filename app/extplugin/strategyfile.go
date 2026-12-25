package extplugin

// 决策点开关（设计稿第 7 节）和 advisors.json（8.1）。
//
// 开关写 HIRO_HOME/strategy.json（hiro.strategy 读的那份）：考试写 "exam.<模式>"，育成写 "produce.<模式>" 里的页面，
// 数据来源加进 "sources"。关的时候只删值等于这个插件 id 的键；其余键原样保留。第一次写之前备份成 strategy.json.bak；
// 读不出来的文件不覆盖。按偶像覆盖（idols.*）不进界面，只提示「部分偶像另有设置」。
//
// advisors.json 列能用的（装了、同意了、没被屏蔽）策略插件，Python 端 hiro.plugins 按它生成外部插件代理。

import (
	"bytes"
	"encoding/json"
	"errors"
	"fmt"
	"os"
	"path/filepath"
	"slices"
	"sort"
)

// DecisionPoint 是一个开关：考试出牌 · 模式 / 育成 · 模式 · 页面 / 数据来源。
type DecisionPoint struct {
	Kind, Mode, Page string
}

// Label 是写给人看的名字（「育成 · H.I.F · 相谈」）。
func (d DecisionPoint) Label() string {
	s := labelOr(kindLabel, d.Kind)
	if d.Mode != "" {
		s += " · " + labelOr(modeLabel, d.Mode)
	}
	if d.Page != "" {
		s += " · " + pageName(d.Page)
	}
	return s
}

// DecisionPoints 展开清单里声明的接管：考试按模式（没写 = 四个模式）、育成按模式 × 页面
// （没写页面 = 这个模式的全部页面一个开关，Page 为空）、数据来源一个开关。
func DecisionPoints(man *Manifest) []DecisionPoint {
	var out []DecisionPoint
	for _, a := range man.Contributes.Advisors {
		modes := a.Modes
		if len(modes) == 0 {
			modes = pluginRules.Modes
		}
		switch a.Kind {
		case "observation_source":
			out = append(out, DecisionPoint{Kind: a.Kind})
		case "exam_advisor":
			for _, md := range modes {
				out = append(out, DecisionPoint{Kind: a.Kind, Mode: md})
			}
		case "produce_advisor":
			for _, md := range modes {
				if len(a.Pages) == 0 {
					out = append(out, DecisionPoint{Kind: a.Kind, Mode: md})
				}
				for _, p := range a.Pages {
					out = append(out, DecisionPoint{Kind: a.Kind, Mode: md, Page: p})
				}
			}
		}
	}
	return out
}

func (m *Manager) strategyPath() string { return filepath.Join(m.Home, "strategy.json") }

// readStrategy 读 strategy.json（没有 = 空）；读不出来报错（不能覆盖）。
func (m *Manager) readStrategy() (map[string]any, []byte, error) {
	b, err := os.ReadFile(m.strategyPath())
	if errors.Is(err, os.ErrNotExist) {
		return map[string]any{}, nil, nil
	}
	if err != nil {
		return nil, nil, fmt.Errorf("读不了 strategy.json：%w", err)
	}
	var d map[string]any
	dec := json.NewDecoder(bytes.NewReader(b))
	dec.UseNumber() // 别的键里的大整数（options 里的预算、种子之类）原样写回，不变成 float64
	if err := dec.Decode(&d); err != nil || d == nil {
		return nil, b, fmt.Errorf("strategy.json 不是合法的 JSON 对象，开关先不能用（请先改好或删掉这个文件）")
	}
	return d, b, nil
}

// StrategyError 是 strategy.json 读不出来的原因（能读为 ""）：界面上开关禁用并写明。
func (m *Manager) StrategyError() string {
	if _, _, err := m.readStrategy(); err != nil {
		return err.Error()
	}
	return ""
}

// pages 是一个育成开关对应的页面（Page 为空 = 全部育成页面）
func (d DecisionPoint) pages() []string {
	if d.Page != "" {
		return []string{d.Page}
	}
	if d.Mode == "tops" {
		return pluginRules.TopsPages
	}
	return pluginRules.ProducePages
}

// builtinMark 是 strategy.json 里「这一层退回内置」的写法（hiro.strategy._id_or_builtin 认的值）。
const builtinMark = "builtin"

// effectiveExam / effectiveProduce 是全局层里这个模式（这一页）实际生效的值：按模式的键写了就用它（含 "builtin"），
// 没写才回退到全局 exam / produce[页面]，和 hiro.strategy 的查找顺序一致。
func effectiveExam(d map[string]any, mode string) string {
	if s, ok := d["exam."+mode].(string); ok {
		return s
	}
	s, _ := d["exam"].(string)
	return s
}

func effectiveProduce(d map[string]any, mode, page string) string {
	if pm, _ := d["produce."+mode].(map[string]any); pm != nil {
		if s, ok := pm[page].(string); ok {
			return s
		}
	}
	pm, _ := d["produce"].(map[string]any)
	s, _ := pm[page].(string)
	return s
}

func pluginOwner(s string) string {
	if s == builtinMark {
		return ""
	}
	return s
}

// ownerIn 是 d（strategy.json 的全局层）里这个决策点实际归谁（没写、写 builtin 为 ""）；
// 育成整模式开关要每一页都归同一个插件才算，有页面没写或归不同插件时为 ""（打开时照旧先问）。
func ownerIn(d map[string]any, dp DecisionPoint) string {
	switch dp.Kind {
	case "exam_advisor":
		return pluginOwner(effectiveExam(d, dp.Mode))
	case "produce_advisor":
		owner := ""
		for i, p := range dp.pages() {
			s := pluginOwner(effectiveProduce(d, dp.Mode, p))
			if s == "" || i > 0 && s != owner {
				return ""
			}
			owner = s
		}
		return owner
	}
	return ""
}

// otherOwner 是这个决策点里实际归别的插件（不是 id）的那一个（含全局 exam / produce 回退）：育成整模式开关里
// 只要有一页归别人就算；没有为 ""。打开前用它决定要不要先问「现在由 X 接管」。
func otherOwner(d map[string]any, dp DecisionPoint, id string) string {
	switch dp.Kind {
	case "exam_advisor":
		if s := pluginOwner(effectiveExam(d, dp.Mode)); s != "" && s != id {
			return s
		}
	case "produce_advisor":
		for _, p := range dp.pages() {
			if s := pluginOwner(effectiveProduce(d, dp.Mode, p)); s != "" && s != id {
				return s
			}
		}
	}
	return ""
}

// DecisionOwner 是这个决策点现在在 strategy.json 里归哪个插件（全局层；没写为 ""）。
func (m *Manager) DecisionOwner(kind, mode, page string) (string, error) {
	d, _, err := m.readStrategy()
	if err != nil {
		return "", err
	}
	return ownerIn(d, DecisionPoint{kind, mode, page}), nil
}

// InSources 是数据来源插件 id 在不在 strategy.json 的 sources 里。
func (m *Manager) InSources(id string) bool {
	d, _, err := m.readStrategy()
	return err == nil && slices.Contains(stringList(d["sources"]), id)
}

// IdolOverride 是偶像层（idols.*）有没有写这个决策点（界面上写「部分偶像另有设置」）。
func (m *Manager) IdolOverride(kind, mode, page string) bool {
	d, _, err := m.readStrategy()
	return err == nil && idolOverrideIn(d, DecisionPoint{kind, mode, page})
}

func idolOverrideIn(d map[string]any, dp DecisionPoint) bool {
	kind, mode := dp.Kind, dp.Mode
	idols, _ := d["idols"].(map[string]any)
	for _, v := range idols {
		layer, _ := v.(map[string]any)
		switch kind {
		case "exam_advisor":
			if _, ok := layer["exam."+mode]; ok {
				return true
			}
			if _, ok := layer["exam"]; ok {
				return true
			}
		case "produce_advisor":
			for _, key := range []string{"produce." + mode, "produce"} {
				pm, _ := layer[key].(map[string]any)
				for _, p := range dp.pages() {
					if _, ok := pm[p]; ok {
						return true
					}
				}
			}
		}
	}
	return false
}

func stringList(v any) []string {
	var out []string
	if xs, ok := v.([]any); ok {
		for _, x := range xs {
			if s, ok := x.(string); ok {
				out = append(out, s)
			}
		}
	}
	return out
}

// SetDecisionPoint 打开 / 关上插件 id 对一个决策点的接管。打开要求插件已启用、清单里声明了这个决策点；
// 关上只删值等于 id 的键。
func (m *Manager) SetDecisionPoint(id, kind, mode, page string, on bool) error {
	dp := DecisionPoint{kind, mode, page}
	if on {
		m.mu.Lock()
		man, enabled := m.installed[id], m.exts[id] != nil
		m.mu.Unlock()
		if man == nil || !enabled {
			return fmt.Errorf("「%s」没有启用，不能接管", id)
		}
		if !slices.Contains(DecisionPoints(man), dp) {
			return fmt.Errorf("「%s」没有声明能接管 %s", id, dp.Label())
		}
	}
	d, raw, err := m.readStrategy()
	if err != nil {
		return err
	}
	switch kind {
	case "exam_advisor":
		key := "exam." + mode
		if on {
			d[key] = id
		} else if s, _ := d[key].(string); s == id {
			delete(d, key)
		}
		if !on && effectiveExam(d, mode) == id {
			d[key] = builtinMark // 全局 exam 也写着它：只删模式键会回退到全局、照样由它接管，这一模式明确退回内置
		}
	case "produce_advisor":
		key := "produce." + mode
		pm, _ := d[key].(map[string]any)
		if pm == nil {
			pm = map[string]any{}
		}
		for _, p := range dp.pages() {
			if on {
				pm[p] = id
			} else if s, _ := pm[p].(string); s == id {
				delete(pm, p)
			}
			if !on {
				if g, _ := d["produce"].(map[string]any); g != nil {
					if s, _ := g[p].(string); s == id {
						if _, set := pm[p]; !set {
							pm[p] = builtinMark // 全局 produce 这一页也归它：明确退回内置
						}
					}
				}
			}
		}
		if len(pm) == 0 {
			delete(d, key)
		} else {
			d[key] = pm
		}
	case "observation_source":
		src := slices.DeleteFunc(stringList(d["sources"]), func(s string) bool { return s == id })
		if on {
			src = append(src, id)
		}
		list := make([]any, len(src))
		for i, s := range src {
			list[i] = s
		}
		d["sources"] = list
	default:
		return fmt.Errorf("不认识的决策点种类 %q", kind)
	}
	return m.writeStrategy(d, raw)
}

// RemoveStrategyKeys 删掉插件 id 在 strategy.json 里的全局设置（卸载时问过用户）；返回删了几处。
func (m *Manager) RemoveStrategyKeys(id string) (int, error) {
	d, raw, err := m.readStrategy()
	if err != nil {
		return 0, err
	}
	n := 0
	for k, v := range d {
		switch x := v.(type) {
		case string:
			if x == id && (k == "exam" || len(k) > 5 && k[:5] == "exam.") {
				delete(d, k)
				n++
			}
		case map[string]any:
			if k == "produce" || len(k) > 8 && k[:8] == "produce." {
				for p, s := range x {
					if s == id {
						delete(x, p)
						n++
					}
				}
				if len(x) == 0 {
					delete(d, k)
				}
			}
		}
	}
	if src := stringList(d["sources"]); slices.Contains(src, id) {
		src = slices.DeleteFunc(src, func(s string) bool { return s == id })
		list := make([]any, len(src))
		for i, s := range src {
			list[i] = s
		}
		d["sources"] = list
		n++
	}
	if n == 0 {
		return 0, nil
	}
	return n, m.writeStrategy(d, raw)
}

// StrategyKeys 是插件 id 在 strategy.json 全局层占的决策点数（卸载时决定要不要问）。
func (m *Manager) StrategyKeys(id string) int {
	d, _, err := m.readStrategy()
	if err != nil {
		return 0
	}
	n := 0
	for k, v := range d {
		switch x := v.(type) {
		case string:
			if x == id && (k == "exam" || len(k) > 5 && k[:5] == "exam.") {
				n++
			}
		case map[string]any:
			if k == "produce" || len(k) > 8 && k[:8] == "produce." {
				for _, s := range x {
					if s == id {
						n++
					}
				}
			}
		}
	}
	if slices.Contains(stringList(d["sources"]), id) {
		n++
	}
	return n
}

// writeStrategy 写回 strategy.json（原子换）；原文件存在、还没备份过时先备份成 strategy.json.bak。
func (m *Manager) writeStrategy(d map[string]any, raw []byte) error {
	path := m.strategyPath()
	if raw != nil {
		if _, err := os.Stat(path + ".bak"); errors.Is(err, os.ErrNotExist) {
			if err := os.WriteFile(path+".bak", raw, 0o644); err != nil {
				return fmt.Errorf("strategy.json 备份不了，没有改：%w", err)
			}
		}
	}
	if _, ok := d["version"]; !ok {
		d["version"] = 1
	}
	b, err := json.MarshalIndent(d, "", "  ")
	if err != nil {
		return err
	}
	tmp := path + ".tmp"
	if err := os.WriteFile(tmp, append(b, '\n'), 0o644); err != nil {
		return err
	}
	return os.Rename(tmp, path)
}

// advisorsEntry 是 advisors.json 里的一项。
type advisorsEntry struct {
	ID         string        `json:"id"`
	Name       string        `json:"name"`
	Version    string        `json:"version"`
	Dir        string        `json:"dir"`
	Command    []string      `json:"command"`
	Advisors   []AdvisorDecl `json:"advisors"`
	UsesHidden bool          `json:"uses_hidden,omitempty"`
	Source     string        `json:"source"` // market-official / market-community / github / local
}

func (m *Manager) advisorsPath() string { return filepath.Join(m.dir(), "advisors.json") }

// writeAdvisorsLocked 按此刻启用着的插件重写 advisors.json（内容没变不写）。
func (m *Manager) writeAdvisorsLocked() {
	if m.Home == "" {
		return
	}
	list := []advisorsEntry{}
	for id, e := range m.exts {
		man := m.installed[id]
		if e == nil || man == nil || len(man.Contributes.Advisors) == 0 {
			continue
		}
		list = append(list, advisorsEntry{ID: id, Name: man.Name, Version: man.Version, Dir: man.Dir, Command: man.Command,
			Advisors: man.Contributes.Advisors, UsesHidden: man.UsesHidden, Source: m.sourceKindLocked(id)})
	}
	sort.Slice(list, func(i, j int) bool { return list[i].ID < list[j].ID })
	b, err := json.MarshalIndent(map[string]any{"version": 1, "plugins": list}, "", "  ")
	if err != nil {
		return
	}
	if old, err := os.ReadFile(m.advisorsPath()); err == nil && bytes.Equal(old, b) {
		return
	}
	if len(list) == 0 {
		if _, err := os.Stat(m.advisorsPath()); errors.Is(err, os.ErrNotExist) {
			return // 没有策略插件也没写过：不建这个文件
		}
	}
	_ = os.MkdirAll(m.dir(), 0o755)
	tmp := m.advisorsPath() + ".tmp"
	if os.WriteFile(tmp, b, 0o644) == nil {
		_ = os.Rename(tmp, m.advisorsPath())
	}
}

func (m *Manager) sourceKindLocked(id string) string {
	switch src := m.sources[id]; src.Type {
	case SourceMarket:
		for _, e := range m.market.Plugins {
			if e.ID == id && e.Tier == "official" {
				return "market-official"
			}
		}
		return "market-community"
	case "github":
		return "github"
	}
	return "local"
}
