package extplugin

// 插件 tab 官方组里的两张「内置」卡：独立考试引擎（gakumas_engine）和 GKMS 育成插件（gkms）。
// 它们随初星助手一起发布，不能单独装卸；开关在设置页，不参与外部插件的接管开关（12-07 用户定 GKMS 走「内置卡」）。

import (
	"os"
	"path/filepath"
	"runtime"
	"sort"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// GkmsID 是随包 GKMS 育成插件在 hiro 里的 id（hiro.plugins.BUNDLED、hiro.strategy.DEFAULT_PRODUCE）。
const GkmsID = "gkms"

// gkmsPages 是 GKMS 默认接管的育成页面（和 hiro.strategy.DEFAULT_PRODUCE["gkms"] 一致）。
var gkmsPages = []string{"ACTION_SELECT", "SELECT_CARD", "SKILL_CARD_CHANGE_1", "SKILL_CARD_CHANGE_2",
	"SKILL_CARD_REMOVAL", "SKILL_CARD_ENHANCE", "CONSULT", "HIF_ROUND_INTERVAL"}

// builtinSettings 是 settings.json 里和两张内置卡有关的开关（读不到当缺省：引擎关、GKMS 开）。
type builtinSettings struct {
	Engine  bool `json:"exam_engine_gakumas"`
	Seed    bool `json:"exam_engine_seedlock"`
	GkmsOff bool `json:"gkms_off"`
}

func (m *Manager) builtinSettings() builtinSettings {
	var st builtinSettings
	if m.Home != "" {
		readJSON(filepath.Join(m.Home, "settings.json"), &st)
	}
	return st
}

// engineSeedlock 是设置页里独立考试引擎和它的「种子还原」是不是都开着。
func (m *Manager) engineSeedlock() bool {
	st := m.builtinSettings()
	return st.Engine && st.Seed
}

// engineEntry 是内置考试出牌引擎那张卡；说明和状态跟着设置走。
func (m *Manager) engineEntry() tabEntry {
	st := m.builtinSettings()
	desc := "可选的考试出牌搜索（实验）。缺省只用画面上看得到的信息；「种子还原」另开，开了的对局单独标记"
	status := "未开启"
	switch {
	case st.Engine && st.Seed:
		desc = "可选的考试出牌搜索（实验）。现在开着「种子还原」：会反推随机种子、提前知道抽牌，这类对局单独标记、不算进正常战绩"
		status = "已开启 · 种子还原开着"
	case st.Engine:
		status = "已开启"
	}
	e := MarketEntry{ID: EngineID, Name: "考试出牌引擎", Author: "初星助手", Category: "exam", Tier: "official", Description: desc}
	e.Manifest.Contributes.Advisors = []AdvisorDecl{{Kind: "exam_advisor"}}
	return tabEntry{MarketEntry: e, builtin: true, status: status}
}

// gkmsHome 按 hiro.gkms.locate 的顺序找本机的 GKMS：HIRO_GKMS_HOME → Windows %LOCALAPPDATA%\Programs\GKMS（本身或下一层）
// → ~/github/_ext/GKMSProject；要求 GakumasCLI/produce 下有三个模块、主数据目录在。找不到为 ""。
func gkmsHome() string {
	var cands []string
	if env := os.Getenv("HIRO_GKMS_HOME"); env != "" {
		cands = []string{env}
	} else {
		if lad := os.Getenv("LOCALAPPDATA"); lad != "" && runtime.GOOS == "windows" {
			base := filepath.Join(lad, "Programs", "GKMS")
			cands = append(cands, base)
			if entries, err := os.ReadDir(base); err == nil {
				var subs []string
				for _, en := range entries {
					if en.IsDir() {
						subs = append(subs, filepath.Join(base, en.Name()))
					}
				}
				sort.Strings(subs)
				cands = append(cands, subs...)
			}
		}
		if home, err := os.UserHomeDir(); err == nil {
			cands = append(cands, filepath.Join(home, "github", "_ext", "GKMSProject"))
		}
	}
	for _, c := range cands {
		ok := true
		for _, f := range []string{"hajime_route.py", "nia_route.py", "pickv.py"} {
			if st, err := os.Stat(filepath.Join(c, "GakumasCLI", "produce", f)); err != nil || st.IsDir() {
				ok = false
				break
			}
		}
		if st, err := os.Stat(filepath.Join(c, "GakumasCLI", "ro", "master", "tables")); ok && err == nil && st.IsDir() {
			return c
		}
	}
	return ""
}

// gkmsEntry 是 GKMS 育成插件那张卡：没装 GKMS / 设置里关了 / 开着。
func (m *Manager) gkmsEntry() tabEntry {
	desc := "初的选行动按 GKMS 路线规划；选卡、换卡、删卡、强化，以及相談和轮间里买卡，按 GKMS 选卡包。算不了的步交回内置"
	status := "已开启"
	switch {
	case m.builtinSettings().GkmsOff:
		status = "设置里关掉了"
	case m.gkmsFound() == "":
		status = "本机没装 GKMS，不起作用"
	}
	e := MarketEntry{ID: GkmsID, Name: "GKMS 育成路线", Author: "GKMS（yuzeis）· 适配：初星助手", Category: "produce",
		Tier: "official", Description: desc}
	e.Manifest.Contributes.Advisors = []AdvisorDecl{{Kind: "produce_advisor", Pages: gkmsPages}}
	return tabEntry{MarketEntry: e, builtin: true, status: status}
}

// gkmsFound 是找到的 GKMS 目录（测试可以换掉）。
func (m *Manager) gkmsFound() string {
	if m.findGkms != nil {
		return m.findGkms()
	}
	return gkmsHome()
}

func isBuiltinID(id string) bool { return id == EngineID || id == GkmsID }

// builtinReadme 是内置卡「说明」栏。
func (m *Manager) builtinReadme(c *ui.Context, e tabEntry) {
	switch e.ID {
	case GkmsID:
		kit.Note(c, e.Description+"。")
		kit.Note(c, "它调用你本机装的 GKMS（作者 yuzeis），GKMS 本身不随初星助手发布，要你自己装；"+
			"第一次用到某张偶像卡时会联网取这张卡的选卡包。装了 GKMS 就默认开着，不想用在设置里关掉。")
		if home := m.gkmsFound(); home != "" {
			kit.KV(c, "找到的 GKMS", home)
		}
	default:
		kit.Note(c, e.Description+"。用 gakumas-engine（huochai67，MIT）在可见信息上搜索出牌；没装好或关着时用助手自带的出牌。")
	}
}

// builtinPerms 是内置卡「权限与接管」栏：接管什么、开关在哪、strategy.json 里哪些地方被别的插件盖掉了。
func (m *Manager) builtinPerms(c *ui.Context, h plugin.Host, e tabEntry) {
	switch e.ID {
	case GkmsID:
		ui.Text(c, "接管育成：选行动（初）、选技能卡、换卡、删卡、强化、相談和轮间里的买卡。").FontSize(kit.FSmall).TextColor(kit.Ink).Wrap()
		kit.Note(c, "开关在「设置 → 常规与培育 → 育成（GKMS）」。它不参与插件的接管开关；某一页不想让它管，在 strategy.json 里写 builtin。")
		for _, o := range m.gkmsOverrides() {
			ui.Text(c, o).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
		}
	default:
		ui.Text(c, "接管常规考试的出牌：H.I.F 选拔和本战、初的中間和最終、N.I.A 试镜。课程和偶像之路仍用内置出牌。").
			FontSize(kit.FSmall).TextColor(kit.Ink).Wrap()
		kit.Note(c, "开关在「设置 → 常规与培育 → 考试出牌」。它不参与插件的接管开关。")
		for _, o := range m.engineOverrides() {
			ui.Text(c, o+"，这个模式不用内置引擎。").FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
		}
	}
	if kit.Secondary(c, "去设置").Key("builtin-settings-" + e.ID).Clicked() {
		h.OpenPanel("settings", "general")
	}
}

// gkmsOverrides 是 strategy.json 全局层里 GKMS 默认页面被盖掉的地方（别的插件或 builtin）。
func (m *Manager) gkmsOverrides() []string {
	d, _, err := m.readStrategy()
	if err != nil {
		return nil
	}
	var out []string
	add := func(where string, pm map[string]any) {
		for _, p := range gkmsPages {
			s, _ := pm[p].(string)
			switch {
			case s == "" || s == GkmsID:
			case s == builtinMark:
				out = append(out, where+pageName(p)+" 写了用内置")
			default:
				out = append(out, where+pageName(p)+" 由「"+s+"」接管")
			}
		}
	}
	if pm, _ := d["produce"].(map[string]any); pm != nil {
		add("", pm)
	}
	for _, md := range pluginRules.Modes {
		if pm, _ := d["produce."+md].(map[string]any); pm != nil {
			add(labelOr(modeLabel, md)+" · ", pm)
		}
	}
	return out
}
