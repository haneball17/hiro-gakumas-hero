package extplugin

// 插件 tab（设计稿 docs/ryugi/specs/2026-12-07-plugin-market-design.md 第 4 节）：内置页面「插件」，
// 标题栏「市场 / 已安装」两段；市场左栏搜索 + 分类 + 官方 / 社区两组卡片，右栏详情（说明 / 权限与接管 / 版本）；
// 已安装栏沿用原来「管理插件」页的卡片和从 GitHub / 文件夹安装。打局时会改插件目录的按钮都禁用。

import (
	"context"
	"fmt"
	"io"
	"net/http"
	"strings"
	"time"
	"unicode/utf8"

	"github.com/egoist/mygo/ui"
	"github.com/egoist/mygo/ui/markdown"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

// TabID 是插件 tab 的内置插件 id。带点号：外部插件 id 只能是小写字母、数字和 -（idRe），
// 不会和以前装的外部插件重名（原来用 "plugins"，旧版允许外部插件叫这个名字，升级后会被当成重名加载不了）。
const TabID = "hiro.plugins"

// EngineID 是内置考试出牌引擎在市场里占的 id（官方组一张「内置」卡）。
const EngineID = "gakumas_engine"

// marketStale 是打开插件 tab 时目录多旧就自动刷新一次。
const marketStale = 10 * time.Minute

type tabCategory struct{ id, label string }

var tabCategories = []tabCategory{{"all", "全部"}, {"exam", "考试出牌"}, {"produce", "育成"}, {"source", "数据来源"}, {"tools", "面板与工具"}}

func categoryLabel(id string) string {
	for _, c := range tabCategories[1:] {
		if c.id == id {
			return c.label
		}
	}
	return "面板与工具"
}

func categoryColor(id string) (ui.Color, ui.Color) {
	switch id {
	case "exam":
		return kit.Brand, kit.BrandT
	case "produce":
		return kit.Good, kit.GoodT
	case "source":
		return kit.Blue, kit.BlueT
	}
	return kit.Ink2, kit.Surface2
}

var kindLabel = map[string]string{"exam_advisor": "考试出牌", "produce_advisor": "育成", "observation_source": "数据来源"}
var modeLabel = map[string]string{"tops": "TOPS", "hif": "H.I.F", "hajime": "初", "nia": "N.I.A", "tower": "偶像之路"}

// tabState 是插件 tab 的界面状态（只在界面线程读写）。
type tabState struct {
	route      string
	view       int // 0 市场 1 已安装
	query      string
	cat        int
	sel        string // 选中的插件 id
	detailTab  int    // 0 说明 1 权限与接管 2 版本
	details    map[string]*MarketDetail
	detailErr  map[string]string
	loading    map[string]bool
	refreshed  bool // 这次打开程序后自动刷新过了
	refreshing bool
	techOpen   bool           // 权限页「技术详情」展开着
	gen        int            // 市场目录代次：刷新成功换了目录就加一，旧代次发出的详情请求回来时丢掉
	confirm    *toggleConfirm // 等用户确认换接管
}

// TabPlugin 是内置的「插件」页（侧栏「页面」组一项）。
func (m *Manager) TabPlugin() *plugin.Plugin {
	draw := func(c *ui.Context, h plugin.Host, route string) { m.Tab(c, h, route) }
	return &plugin.Plugin{ID: TabID, Name: "插件", Icon: kit.IcPuzzle, Panel: draw, Page: draw}
}

// Tab 画插件 tab。route 是 "installed" 时打开到「已安装」栏、"market" 时到「市场」（换了 route 才切，之后用户自己点）。
func (m *Manager) Tab(c *ui.Context, h plugin.Host, route string) {
	if route != m.tab.route {
		m.tab.route = route
		switch route {
		case "installed":
			m.tab.view = 1
		case "market":
			m.tab.view = 0
		}
	}
	if m.tab.view == 0 {
		m.autoRefresh(h) // 只在看市场时连网
	}
	live := liveJob(h)
	anyBusy := len(m.busy) > 0
	st := m.Market()
	m.mu.Lock()
	m.initLocked()
	installedN := len(m.installed)
	m.mu.Unlock()

	ui.Row(c).Key("plugins-head").Gap(kit.S4).AlignItems(ui.Center).Wrap().Children(func() {
		kit.Tabs(c, "plugins-view", &m.tab.view, "市场", fmt.Sprintf("已安装 · %d", installedN))
		ui.Spacer(c)
		switch {
		case m.tab.refreshing:
			ui.Text(c, "正在刷新…").FontSize(kit.FNote).TextColor(kit.Ink3)
		case st.Err != "" && !st.FetchedAt.IsZero():
			ui.Text(c, "市场暂时连不上，显示的是 "+clock(st.FetchedAt)+" 的结果").FontSize(kit.FNote).TextColor(kit.BadInk)
		case st.Err != "":
			ui.Text(c, "市场暂时连不上，只显示内置和已安装的插件").FontSize(kit.FNote).TextColor(kit.BadInk)
		case !st.FetchedAt.IsZero():
			ui.Text(c, clock(st.FetchedAt)+" 查过").FontSize(kit.FNote).TextColor(kit.Ink3)
		}
		if kit.Ghost(c.Key("market-refresh"), "刷新").Disabled(m.tab.refreshing).Clicked() {
			m.refresh(h)
		}
	})
	m.noteBlock(c)
	if live {
		kit.Note(c, "正在打局，打完再改。安装、更新、退回、卸载都要等这局结束。")
	}
	if m.tab.view == 1 {
		m.installedBody(c, h, live, anyBusy)
		return
	}
	// 宽的时候左右两栏；放不下（对话模式的右侧面板、窗口拉窄）就换行成上下排，详情不用横向滚动
	ui.Row(c).Key("market").Gap(kit.S6).Wrap().AlignItems(ui.Start).Children(func() {
		ui.Column(c).Key("market-list").Width(440).Shrink(1).MinWidth(260).Gap(kit.S3).Children(func() { m.marketList(c, h, st, live, anyBusy) })
		ui.Column(c).Key("market-detail").Basis(360).MinWidth(300).Grow(1).Gap(kit.S3).Children(func() { m.marketDetail(c, h, st, live, anyBusy) })
	})
	m.installConfirmBox(c, h, live, anyBusy)
}

func clock(t time.Time) string {
	t = t.Local()
	if y, mo, d := time.Now().Date(); t.Year() != y || t.Month() != mo || t.Day() != d {
		return t.Format("1 月 2 日 15:04")
	}
	return t.Format("15:04")
}

// autoRefresh：打开程序后第一次画插件 tab、目录比 marketStale 旧时，后台刷新一次。
func (m *Manager) autoRefresh(h plugin.Host) {
	if m.tab.refreshed {
		return
	}
	m.tab.refreshed = true
	m.mu.Lock()
	at := m.market.FetchedAt
	m.mu.Unlock()
	if m.now().Sub(at) > marketStale {
		m.refresh(h)
	}
}

func (m *Manager) refresh(h plugin.Host) {
	if m.tab.refreshing {
		return
	}
	m.tab.refreshing = true
	h.Go(func() func() {
		err := m.RefreshMarket(context.Background()) // 失败原因记在 marketErr，标题栏显示
		return func() {
			m.tab.refreshing = false
			if err != nil {
				return // 没拿到新目录：已经显示的详情留着，不要变成「作者没写说明」「没读到版本」
			}
			m.tab.gen++ // 目录换了：详情重拉，还在路上的旧请求作废
			m.tab.details, m.tab.detailErr, m.tab.loading = nil, nil, nil
			if m.tab.sel != "" {
				m.loadDetail(h, m.tab.sel)
			}
		}
	})
}

// entry 是列表里的一项：市场目录项，或内置引擎（builtin）。
type tabEntry struct {
	MarketEntry
	builtin bool
	status  string // 内置卡的开关状态（「已开启」「未开启」…），市场插件为空
}

func (m *Manager) tabEntries(st MarketState) []tabEntry {
	out := []tabEntry{m.engineEntry(), m.gkmsEntry()}
	for _, e := range st.Entries {
		if _, blocked := st.Blocked[e.ID]; !blocked {
			out = append(out, tabEntry{MarketEntry: e})
		}
	}
	return out
}

// matches 按搜索词（名称、作者、简介、id，不分大小写）和分类筛。
func (t *tabState) matches(e tabEntry) bool {
	if cat := tabCategories[t.cat].id; cat != "all" && e.Category != cat {
		return false
	}
	q := strings.ToLower(strings.TrimSpace(t.query))
	if q == "" {
		return true
	}
	for _, s := range []string{e.Name, e.Author, e.Description, e.ID} {
		if strings.Contains(strings.ToLower(s), q) {
			return true
		}
	}
	return false
}

func (m *Manager) marketList(c *ui.Context, h plugin.Host, st MarketState, live, anyBusy bool) {
	c.Key("market-search")
	ui.TextInput(c, &m.tab.query).Placeholder("搜索插件（名称、作者、简介）").FontSize(kit.FSmall)
	labels := make([]string, len(tabCategories))
	for i, cat := range tabCategories {
		labels[i] = cat.label
	}
	kit.Tabs(c, "market-cat", &m.tab.cat, labels...)
	var official, community []tabEntry
	for _, e := range m.tabEntries(st) {
		if !m.tab.matches(e) {
			continue
		}
		if e.Tier == "official" {
			official = append(official, e)
		} else {
			community = append(community, e)
		}
	}
	if len(official)+len(community) == 0 {
		kit.Note(c, "没有符合条件的插件。")
	}
	for _, g := range []struct {
		title string
		list  []tabEntry
	}{{"官方", official}, {"社区", community}} {
		if len(g.list) == 0 {
			continue
		}
		kit.Section(c, g.title)
		for _, e := range g.list {
			m.marketCard(c, h, e, live, anyBusy)
		}
	}
}

// pluginIcon：没有图标时用分类色块 + 名字首字。
func pluginIcon(c *ui.Context, e tabEntry, size float32) {
	fg, bg := categoryColor(e.Category)
	r, _ := utf8.DecodeRuneInString(e.Name)
	ui.Column(c).Width(size).Height(size).Shrink(0).Radius(size / 4).Background(bg).AlignItems(ui.Center).Justify(ui.Center).Children(func() {
		ui.Text(c, string(r)).FontSize(size * 0.45).FontWeight(650).TextColor(kit.InkOf(fg))
	})
}

func tierTag(c *ui.Context, e tabEntry) {
	switch {
	case e.builtin:
		kit.Tag(c, "内置", kit.Ink2, kit.Surface2)
	case e.Tier == "official":
		kit.Tag(c, "官方", kit.Brand, kit.BrandT)
	default:
		kit.Tag(c, "社区", kit.Blue, kit.BlueT)
	}
}

func formatCount(n int) string {
	if n < 1000 {
		return fmt.Sprint(n)
	}
	k := float64(n) / 1000
	if k < 10 {
		return strings.TrimSuffix(fmt.Sprintf("%.1f", k), ".0") + "k"
	}
	return fmt.Sprintf("%.0fk", k)
}

func ratingText(e tabEntry) string {
	if e.Rating.Count == 0 {
		return "还没有评分"
	}
	return fmt.Sprintf("★ %.1f（%d）", e.Rating.Avg, e.Rating.Count)
}

// entryState：这个插件在本机的状态 → 卡片 / 详情的主按钮。
type entryState struct {
	installed *Manifest
	src       Source
	update    string // 市场上有更新的版本（从市场装的才算）
}

func (m *Manager) entryState(e tabEntry) entryState {
	m.mu.Lock()
	defer m.mu.Unlock()
	s := entryState{installed: m.installed[e.ID], src: m.sources[e.ID]}
	if s.installed != nil && s.src.Type == SourceMarket && m.marketUpdateEligibleLocked(s.src, e) {
		if cmp, ok := CompareVersions(e.Version, s.installed.Version); ok && cmp > 0 {
			s.update = e.Version
		}
	}
	return s
}

// marketUpdateEligibleLocked 是和「已安装」栏一样的更新资格：固定了版本、跳过了这个版本、本机初星助手版本不够的，
// 都不显示「更新到 x」。
func (m *Manager) marketUpdateEligibleLocked(src Source, e tabEntry) bool {
	if src.Pinned || (src.Skip != "" && src.Skip == e.Version) {
		return false
	}
	if u, ok := m.updates.Plugins[e.ID]; ok && u.Version == e.Version && u.Blocked != "" {
		return false
	}
	return checkRequire(e.Manifest.Requires.Hiro, m.AppVersion) == nil
}

// actionButton 是卡片 / 详情的主按钮：安装 / 更新到 x / 已安装。
func (m *Manager) actionButton(c *ui.Context, h plugin.Host, e tabEntry, key string, live, anyBusy bool) {
	if e.builtin {
		return
	}
	s := m.entryState(e)
	switch {
	case s.installed == nil:
		if busy := m.busy[e.ID]; busy != "" {
			ui.Text(c, busy).FontSize(kit.FNote).TextColor(kit.Ink3)
			return
		}
		if kit.Secondary(c, "安装").Key(key + "-install-" + e.ID).Disabled(live || anyBusy).Clicked() {
			m.startMarketInstall(h, e.ID)
		}
	case s.update != "":
		if kit.Secondary(c, "更新到 "+s.update).Key(key + "-update-" + e.ID).Disabled(live || anyBusy).Clicked() {
			m.startUpdate(h, e.ID, s.update, s.update)
		}
	default:
		kit.Tag(c, "已安装 "+s.installed.Version, kit.Good, kit.GoodT)
	}
}

func (m *Manager) marketCard(c *ui.Context, h plugin.Host, e tabEntry, live, anyBusy bool) {
	selected := m.tab.sel == e.ID
	card := kit.Card(c).Key("market-" + e.ID)
	if selected {
		card = card.Border(1, kit.Warn)
	}
	card.Children(func() {
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
			b := ui.ButtonBase(c).Key("market-open-" + e.ID).Label(e.Name).Grow(1).Shrink(1)
			if b.Clicked() {
				m.selectEntry(h, e.ID)
			}
			b.Children(func() {
				ui.Row(c).Grow(1).Justify(ui.Start).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
					pluginIcon(c, e, 36)
					ui.Column(c).Gap(kit.S0).Grow(1).Shrink(1).Children(func() {
						ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
							ui.Text(c, e.Name).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).MaxLines(1)
							if e.Version != "" {
								ui.Text(c, e.Version).FontSize(kit.FTag).TextColor(kit.Ink3)
							}
							tierTag(c, e)
						})
						if e.Description != "" {
							ui.Text(c, e.Description).FontSize(kit.FNote).TextColor(kit.Ink2).MaxLines(1)
						}
						meta := []string{e.Author, categoryLabel(e.Category)}
						if e.status != "" {
							meta = append(meta, e.status)
						}
						if !e.builtin {
							meta = append(meta, ratingText(e), "下载 "+formatCount(e.Downloads))
						}
						ui.Text(c, strings.Join(meta, " · ")).FontSize(kit.FTag).TextColor(kit.Ink3).MaxLines(1)
					})
				})
			})
			m.actionButton(c, h, e, "card", live, anyBusy)
		})
	})
}

// selectEntry 选中一个插件：右栏换成它的详情，市场上的插件后台拉一次 README 和版本。
func (m *Manager) selectEntry(h plugin.Host, id string) {
	m.tab.sel = id
	m.tab.detailTab = 0
	m.loadDetail(h, id)
}

// loadDetail 后台拉一个市场插件的 README 和版本（已有或正在拉就不重复）。回来时目录代次变了就丢掉结果。
func (m *Manager) loadDetail(h plugin.Host, id string) {
	if isBuiltinID(id) || m.tab.loading[id] || m.tab.details[id] != nil {
		return
	}
	if m.tab.loading == nil {
		m.tab.loading = map[string]bool{}
	}
	m.tab.loading[id] = true
	gen := m.tab.gen
	h.Go(func() func() {
		d, err := m.MarketDetail(context.Background(), id)
		return func() {
			if gen != m.tab.gen {
				return // 发请求之后目录刷新过：这份详情可能是旧的，刷新那边会重新拉（loading 已一并清掉）
			}
			delete(m.tab.loading, id)
			if m.tab.details == nil {
				m.tab.details = map[string]*MarketDetail{}
			}
			if m.tab.detailErr == nil {
				m.tab.detailErr = map[string]string{}
			}
			if err != nil {
				m.tab.detailErr[id] = err.Error()
				return
			}
			delete(m.tab.detailErr, id)
			m.tab.details[id] = &d
		}
	})
}

func (m *Manager) marketDetail(c *ui.Context, h plugin.Host, st MarketState, live, anyBusy bool) {
	var e *tabEntry
	for _, x := range m.tabEntries(st) {
		if x.ID == m.tab.sel {
			x := x
			e = &x
		}
	}
	if e == nil {
		kit.EmptyState(c, "market-empty", "选一个插件看详情", "左边点任意一张卡，这里显示说明、要的权限和版本。")
		return
	}
	s := m.entryState(*e)
	ui.Row(c).Gap(kit.S4).AlignItems(ui.Center).Children(func() {
		pluginIcon(c, *e, 56)
		ui.Column(c).Gap(kit.S1).Grow(1).Children(func() {
			ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
				ui.Text(c, e.Name).FontSize(kit.FHead).FontWeight(650).TextColor(kit.Ink)
				tierTag(c, *e)
			})
			meta := []string{e.Author}
			if e.status != "" {
				meta = append(meta, e.status)
			}
			if !e.builtin {
				meta = append(meta, ratingText(*e), "下载 "+formatCount(e.Downloads))
				if !e.Updated.IsZero() {
					meta = append(meta, "更新于 "+e.Updated.Local().Format("2006-01-02"))
				}
			}
			ui.Text(c, strings.Join(meta, " · ")).FontSize(kit.FNote).TextColor(kit.Ink2)
		})
	})
	if !e.builtin {
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
			m.actionButton(c, h, *e, "detail", live, anyBusy)
			ui.Link(c, "去 gakumas.wiki 评分", marketPageURL(e.ID)).FontSize(kit.FNote).TextColor(kit.BrandInk).
				Tooltip("评分要在网页上登录，桌面端不登录")
		})
	}
	if e.Description != "" {
		ui.Text(c, e.Description).FontSize(kit.FSmall).TextColor(kit.Ink2).Wrap()
	}
	if !e.builtin {
		req := e.Manifest.Requires.Hiro
		if req == "" {
			req = "不限"
		} else {
			req = "初星助手 " + req
		}
		kit.KV(c, "版本", e.Version)
		kit.KV(c, "分类", categoryLabel(e.Category))
		kit.KV(c, "需要版本", req)
	}
	kit.Tabs(c, "market-detail-tab", &m.tab.detailTab, "说明", "权限与接管", "版本")
	switch m.tab.detailTab {
	case 0:
		m.detailReadme(c, *e)
	case 1:
		m.detailPerms(c, h, *e, s)
	default:
		m.detailVersions(c, h, *e, s, live, anyBusy)
	}
}

func (m *Manager) detailReadme(c *ui.Context, e tabEntry) {
	if e.builtin {
		m.builtinReadme(c, e)
		return
	}
	d := m.tab.details[e.ID]
	switch {
	case m.tab.loading[e.ID]:
		kit.Loading(c, "正在读说明…")
	case d == nil && m.tab.detailErr[e.ID] != "":
		kit.Note(c, "说明没读到："+m.tab.detailErr[e.ID])
	case d == nil || strings.TrimSpace(d.Readme) == "":
		kit.Note(c, "作者没有写说明。")
	default:
		markdown.View(c, d.Readme, &markdown.Options{LoadImage: httpsImage})
	}
}

// httpsImage：README 里的图片只认绝对 https 地址（不读本机文件、不走 http）。
func httpsImage(raw string) (ui.ImageSource, error) {
	if !strings.HasPrefix(raw, "https://") {
		return nil, fmt.Errorf("只显示 https 图片")
	}
	client := &http.Client{Timeout: 20 * time.Second}
	resp, err := client.Get(raw)
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	if resp.StatusCode/100 != 2 {
		return nil, fmt.Errorf("图片 %s", resp.Status)
	}
	b, err := io.ReadAll(io.LimitReader(resp.Body, 5<<20+1))
	if err != nil {
		return nil, err
	}
	if len(b) > 5<<20 {
		return nil, fmt.Errorf("图片太大")
	}
	return ui.DecodeBitmap(b)
}

// permLines 是一份清单要申请的权限，写成玩家看得懂的话（原始的操作名、命令、面板路径放在「技术详情」里）。
func permLines(man *Manifest) []string {
	var out []string
	if n := len(man.Acts); n > 0 {
		out = append(out, fmt.Sprintf("代你发起 %d 种游戏操作（每次开始前都会先问你）", n))
	}
	if man.UsesHidden {
		out = append(out, "使用画面上看不到的信息（用了的对局单独标记、不算进正常战绩）")
	}
	if n := len(man.Contributes.Tools); n > 0 {
		out = append(out, fmt.Sprintf("给 AI 助手加 %d 个工具", n))
	}
	if man.Contributes.Context {
		out = append(out, "能读你和 AI 助手的对话")
	}
	if len(man.Command) > 0 {
		out = append(out, "在你的电脑上运行它自己的程序（以你本人的权限）")
	}
	if web := man.webPanels(); len(web) > 0 {
		out = append(out, fmt.Sprintf("带 %d 个网页面板", len(web)))
	}
	return out
}

// techLines 是给想核对的人看的原始字段：插件 id、游戏操作名、启动命令、网页面板文件。
func techLines(id string, man *Manifest) []string {
	out := []string{"插件 id：" + id}
	if len(man.Acts) > 0 {
		out = append(out, "游戏操作："+strings.Join(man.Acts, "、"))
	}
	if len(man.Command) > 0 {
		out = append(out, "启动命令："+strings.Join(man.Command, " "))
	}
	if web := man.webPanels(); len(web) > 0 {
		out = append(out, "网页面板："+strings.Join(web, "、"))
	}
	return out
}

// advisorLines 是一份清单能接管的决策点：「考试出牌 · H.I.F / N.I.A」。
func advisorLines(man *Manifest) []string {
	var out []string
	for _, a := range man.Contributes.Advisors {
		line := advisorText(a)
		if a.Trust == "save" {
			line += "（读数按存档级处理：和画面不一样时以插件为准）"
		}
		out = append(out, line)
	}
	return out
}

func permBlock(c *ui.Context, perms, adv []string) {
	if len(perms) == 0 {
		kit.Note(c, "不申请游戏操作和隐藏信息。")
	}
	for _, p := range perms {
		ui.Text(c, p).FontSize(kit.FSmall).TextColor(kit.Ink).Wrap()
	}
	if len(adv) > 0 {
		ui.Text(c, "能接管的决策点：").FontSize(kit.FNote).TextColor(kit.Ink2)
		for _, a := range adv {
			ui.Text(c, a).FontSize(kit.FSmall).TextColor(kit.Ink).Wrap()
		}
	}
}

// detailPerms：没装时是目录里这一版要申请的；装了以后以本机清单为准（开关也按本机清单），市场上有新版时
// 另起一节写「更新到 x 会申请的」，不和已装版本的混在一起。
func (m *Manager) detailPerms(c *ui.Context, h plugin.Host, e tabEntry, s entryState) {
	if e.builtin {
		m.builtinPerms(c, h, e)
		return
	}
	catalog := e.Manifest.asManifest()
	shown := catalog
	if s.installed == nil {
		kit.Section(c, "要申请的权限")
		permBlock(c, permLines(catalog), advisorLines(catalog))
		if len(catalog.Contributes.Advisors) > 0 {
			kit.Note(c, "装上并同意后，才能在这里打开接管。")
		}
	} else {
		shown = s.installed
		kit.Section(c, "现在装的 "+s.installed.Version+" 的权限")
		permBlock(c, permLines(s.installed), advisorLines(s.installed))
		m.decisionToggles(c, h, s.installed, liveJob(h))
		if s.update != "" {
			kit.Section(c, "更新到 "+s.update+" 会申请的权限")
			permBlock(c, permLines(catalog), advisorLines(catalog))
			kit.Note(c, "更新后权限有变化的，要你重新同意才启用。")
		}
	}
	kit.Disclosure(c, "perm-tech-"+e.ID, "技术详情", "", &m.tab.techOpen, func() {
		for _, l := range techLines(e.ID, shown) {
			ui.Text(c, l).FontSize(kit.FNote).TextColor(kit.Ink2).Font(kit.Mono).Wrap()
		}
	})
}

func (m *Manager) detailVersions(c *ui.Context, h plugin.Host, e tabEntry, s entryState, live, anyBusy bool) {
	if e.builtin {
		kit.Note(c, "随初星助手一起更新。")
		return
	}
	if s.installed != nil {
		m.pluginCard(c, h, m.cardInfo(e.ID), live, anyBusy) // 同意 / 停用 / 卸载 / 跳过 / 固定 / 退回沿用已安装卡
	}
	d := m.tab.details[e.ID]
	switch {
	case m.tab.loading[e.ID]:
		kit.Loading(c, "正在读版本…")
	case d == nil:
		kit.Note(c, "版本列表没读到。")
	default:
		kit.Section(c, "审核通过的版本")
		for _, v := range d.Versions {
			ui.Row(c).Key("ver-" + v.Version).Gap(kit.S3).Children(func() {
				ui.Text(c, v.Version).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).Shrink(0)
				if !v.Uploaded.IsZero() {
					ui.Text(c, v.Uploaded.Local().Format("2006-01-02")).FontSize(kit.FNote).TextColor(kit.Ink3).Shrink(0)
				}
				if v.Notes != "" {
					ui.Text(c, v.Notes).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap().Grow(1)
				}
			})
		}
	}
}

// startMarketInstall 是点了市场的「安装」：后台下载核对；回到界面线程，id 和已装的撞了先问要不要覆盖，
// 没撞就看一眼没开局、紧接着换目录（和从 GitHub 装同一套）。
func (m *Manager) startMarketInstall(h plugin.Host, id string) {
	if liveJob(h) {
		m.setNote(errLiveChange.Error(), true)
		return
	}
	if m.busy == nil {
		m.busy = map[string]string{}
	}
	if m.busy[id] != "" {
		return
	}
	m.dropConfirm()
	m.busy[id], m.note = "正在从插件市场下载…", ""
	h.Go(func() func() {
		p, err := m.prepareMarketInstall(context.Background(), id)
		return func() {
			delete(m.busy, id)
			if err != nil {
				m.setNote(err.Error(), true)
				return
			}
			if p.replaces != nil {
				m.dropConfirm()
				m.confirmIn = &installConfirm{gh: p, what: "插件市场的「" + p.man.Name + "」" + p.man.Version,
					old: p.replaces, oldFrom: sourceLabel(p.replacesSrc)}
				return
			}
			m.finishGitHubInstall(h, p, false, nil)
		}
	})
}
