package extplugin

// plugin.json 里策略插件的字段（设计稿第 6 节）：contributes.advisors（能接管的决策点）、uses_hidden、category。
// 允许的种类 / 模式 / 页面 / trust / 分类在 plugin_rules.json：和 gakumas.wiki 服务器上传校验用的是同一份
// （服务器 server/plugin_rules.json），来自 hiro.strategy.PRODUCE_PAGES / EXAM_MODES 和 FIELD_CATALOG，
// tests/test_plugin_rules_sync.py 核对两边没走样。

import (
	_ "embed"
	"encoding/json"
	"fmt"
	"slices"

	"github.com/matto49/hiro-gakumas-hero/app/labels"
)

//go:embed plugin_rules.json
var pluginRulesJSON []byte

var pluginRules = func() (r struct {
	Kinds        []string `json:"kinds"`
	Modes        []string `json:"modes"`
	TopsPages    []string `json:"tops_pages"`
	ProducePages []string `json:"produce_pages"`
	SourcePages  []string `json:"source_pages"`
	Trust        []string `json:"trust"`
	Categories   []string `json:"categories"`
}) {
	if err := json.Unmarshal(pluginRulesJSON, &r); err != nil {
		panic("plugin_rules.json 读不出来：" + err.Error())
	}
	return r
}()

// pageLabel 是育成页面写给人看的名字（权限、接管开关里用）；没列的照原样显示。
var pageLabel = map[string]string{
	"ACTION_SELECT": "选行动", "SELECT_CARD": "选技能卡", "SELECT_DRINK": "选饮料", "CONSULT": "相谈", "STUDY": "授業",
	"OUTING": "外出", "HIF_ROUND_INTERVAL": "轮间", "SELECT_PITEM": "选 P 道具", "EVENT_CHOICE": "事件选项",
	"EXAM_CARD_MOVE": "考试里移动卡", "PDRINK_MAX": "饮料满了", "SPECIAL_GUIDANCE": "特別指導", "FORMATION": "编成",
	"TOWER_FORMATION": "偶像之路编成", "TOWER_RETRY": "偶像之路重打", "QUALIFY_MEMORY": "选拔回忆",
	"SKILL_CARD_CHANGE_1": "换卡（换入）", "SKILL_CARD_CHANGE_2": "换卡（换出）", "SKILL_CARD_REMOVAL": "删卡",
	"SKILL_CARD_ENHANCE": "强化", "PDRINK_MAX_CONFIRM": "饮料满了确认", "NIA_SALES_PLACE": "N.I.A 营业地点",
	"NIA_SALES_EVENT": "N.I.A 营业事件", "NIA_AUDITION_SELECT": "N.I.A 选试镜", "EXAM_RETRY": "考试重打",
}

func labelOr(m map[string]string, k string) string {
	if v := m[k]; v != "" {
		return v
	}
	return k
}

// pageName 是页面写给人看的简体中文名：先用全程序共用的 labels.Page（和对话、运行状态里的叫法一致），
// labels 没收的育成决策页再用 pageLabel，都没有才显示原名。
func pageName(p string) string {
	if v := labels.Page(p); v != "" && v != "—" && v != p { // labels 没收的原样返回
		return v
	}
	return labelOr(pageLabel, p)
}

// validateAdvisors 核对 category 和 contributes.advisors（规则同服务器 validateManifest）。
func validateAdvisors(m *Manifest) error {
	if m.Category != "" && !slices.Contains(pluginRules.Categories, m.Category) {
		return fmt.Errorf("category %q 不认识（exam / produce / source / tools）", m.Category)
	}
	seen := map[string]bool{}
	for _, a := range m.Contributes.Advisors {
		if !slices.Contains(pluginRules.Kinds, a.Kind) {
			return fmt.Errorf("advisors 里的种类 %q 不认识", a.Kind)
		}
		if seen[a.Kind] {
			return fmt.Errorf("advisors 里 %s 写了不止一项（每种最多一项）", a.Kind)
		}
		seen[a.Kind] = true
		for _, md := range a.Modes {
			// TOPS 独立声明，避免旧插件的「全部模式」开关自动获得新增决策点。
			if md == "tops" && a.Kind == "produce_advisor" && len(a.Modes) == 1 {
				continue
			}
			if !slices.Contains(pluginRules.Modes, md) {
				return fmt.Errorf("%s 的模式 %q 不认识", a.Kind, md)
			}
		}
		pages := pluginRules.ProducePages
		if slices.Contains(a.Modes, "tops") {
			pages = pluginRules.TopsPages
		}
		if a.Kind == "observation_source" {
			pages = pluginRules.SourcePages
		}
		for _, p := range a.Pages {
			if !slices.Contains(pages, p) {
				return fmt.Errorf("%s 的页面 %q 不在允许列表里", a.Kind, p)
			}
		}
		if a.Trust != "" && !slices.Contains(pluginRules.Trust, a.Trust) {
			return fmt.Errorf("%s 的 trust %q 只能是 save / screen / infer", a.Kind, a.Trust)
		}
	}
	return nil
}

func findAdvisor(list []AdvisorDecl, kind string) (AdvisorDecl, bool) {
	for _, a := range list {
		if a.Kind == kind {
			return a, true
		}
	}
	return AdvisorDecl{}, false
}

// advisorsCovered 是同意过的接管范围盖得住 want：每一项的种类同意过，模式、页面都在同意过的里面，trust 没变。
// 不写 modes / pages 表示「全部」：同意过「全部」的盖得住任何写法，同意过具体几项的盖不住「全部」。
func advisorsCovered(have, want []AdvisorDecl) bool {
	for _, w := range want {
		h, ok := findAdvisor(have, w.Kind)
		if slices.Contains(w.Modes, "tops") != slices.Contains(h.Modes, "tops") {
			return false
		}
		if !ok || h.Trust != w.Trust || !subsetAll(h.Modes, w.Modes) || !subsetAll(h.Pages, w.Pages) {
			return false
		}
	}
	return true
}

// subsetAll：want ⊆ have，空表示全部
func subsetAll(have, want []string) bool {
	if len(have) == 0 {
		return true
	}
	if len(want) == 0 {
		return false
	}
	for _, x := range want {
		if !slices.Contains(have, x) {
			return false
		}
	}
	return true
}

// advisorChanges 是和同意过的比，新要的接管 / 隐藏信息（「新增接管：育成 · H.I.F · 相谈」「开始使用隐藏信息」）。
func advisorChanges(ap Approval, want []AdvisorDecl, usesHidden bool) []string {
	var out []string
	for _, w := range want {
		h, had := findAdvisor(ap.Advisors, w.Kind)
		kind := labelOr(kindLabel, w.Kind)
		if !had {
			out = append(out, "新增接管："+advisorText(w))
			continue
		}
		for _, md := range newItems(h.Modes, w.Modes) {
			out = append(out, "新增接管："+kind+" · "+labelOr(modeLabel, md))
		}
		for _, p := range newItems(h.Pages, w.Pages) {
			out = append(out, "新增接管："+kind+" · "+pageName(p))
		}
		if h.Trust != w.Trust {
			out = append(out, fmt.Sprintf("%s的读数可信度从 %q 改成 %q", kind, h.Trust, w.Trust))
		}
	}
	if usesHidden && !ap.UsesHidden {
		out = append(out, "开始使用隐藏信息（这类对局单独标记、战绩单列）")
	}
	return out
}

func newItems(have, want []string) []string {
	if len(have) == 0 {
		return nil
	}
	if len(want) == 0 {
		return []string{"全部"}
	}
	var out []string
	for _, x := range want {
		if !slices.Contains(have, x) {
			out = append(out, x)
		}
	}
	return out
}

// advisorText 是一项接管写给人看：「育成 · H.I.F · 相谈、选行动」。
func advisorText(a AdvisorDecl) string {
	s := labelOr(kindLabel, a.Kind)
	modes := "全部模式"
	if len(a.Modes) > 0 {
		modes = ""
		for i, md := range a.Modes {
			if i > 0 {
				modes += " / "
			}
			modes += labelOr(modeLabel, md)
		}
	}
	if a.Kind != "observation_source" || len(a.Modes) > 0 {
		s += " · " + modes
	}
	for i, p := range a.Pages {
		if i == 0 {
			s += " · "
		} else {
			s += "、"
		}
		s += pageName(p)
	}
	return s
}
