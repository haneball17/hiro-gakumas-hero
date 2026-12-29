package extplugin

// 插件市场的目录（设计稿 docs/ryugi/specs/2026-12-07-plugin-market-design.md 第 4、5 节）：从 gakumas.wiki 的
// /api/plugins 拿已上架的插件（审核过的版本、评分、下载量）和屏蔽名单，带 ETag 条件请求，缓存到
// HIRO_HOME/plugins/market.json；连不上时用缓存。屏蔽名单里的已装插件停用（不自动删）。

import (
	"context"
	"encoding/json"
	"fmt"
	"io"
	"net/http"
	"net/url"
	"os"
	"path/filepath"
	"strings"
	"time"
)

const defaultMarketAPI = "https://gakumas.wiki/api/plugins"

// marketAPI 是市场目录地址：环境变量 HIRO_MARKET_API 可换（测试用本机假服务）。
func marketAPI() string {
	if v := strings.TrimRight(strings.TrimSpace(os.Getenv("HIRO_MARKET_API")), "/"); v != "" {
		return v
	}
	return defaultMarketAPI
}

// trustedMarketURL：能不能从这个地址拿市场的目录 / 包——https 的 gakumas.wiki；HIRO_MARKET_API 换了地址时同协议同主机的也认。
func trustedMarketURL(raw string) bool {
	u, err := url.Parse(raw)
	if err != nil || u.Host == "" {
		return false
	}
	if u.Scheme == "https" && strings.EqualFold(u.Hostname(), "gakumas.wiki") && (u.Port() == "" || u.Port() == "443") {
		return true
	}
	if v := strings.TrimSpace(os.Getenv("HIRO_MARKET_API")); v != "" {
		if base, err := url.Parse(v); err == nil && base.Host != "" && base.Scheme == u.Scheme && base.Host == u.Host {
			return true
		}
	}
	return false
}

// AdvisorDecl 是策略插件在 plugin.json 里声明能接管的决策点（第 6 节）。
type AdvisorDecl struct {
	Kind  string   `json:"kind"`
	Modes []string `json:"modes,omitempty"`
	Pages []string `json:"pages,omitempty"`
	Trust string   `json:"trust,omitempty"`
}

// MarketManifest 是目录里带的最新版清单摘要（只读展示：权限、决策点、要求的版本）。
type MarketManifest struct {
	ID          string   `json:"id"`
	Name        string   `json:"name"`
	Version     string   `json:"version"`
	Description string   `json:"description,omitempty"`
	Category    string   `json:"category,omitempty"`
	UsesHidden  bool     `json:"uses_hidden,omitempty"`
	Acts        []string `json:"acts,omitempty"`
	Command     []string `json:"command,omitempty"`
	Requires    struct {
		Hiro string `json:"hiro,omitempty"`
	} `json:"requires"`
	Contributes struct {
		Advisors []AdvisorDecl     `json:"advisors,omitempty"`
		Tools    []json.RawMessage `json:"tools,omitempty"`
		Context  bool              `json:"context,omitempty"`
		Panels   []Panel           `json:"panels,omitempty"`
	} `json:"contributes"`
}

// asManifest 把目录里的权限摘要拼成一份 Manifest（只用来比权限：acts、AI 工具、上下文、启动命令、网页面板、接管、隐藏信息）
func (mm MarketManifest) asManifest() *Manifest {
	m := &Manifest{ID: mm.ID, Name: mm.Name, Version: mm.Version, Command: mm.Command, Acts: mm.Acts, UsesHidden: mm.UsesHidden}
	m.Contributes.Tools = make([]Tool, len(mm.Contributes.Tools))
	m.Contributes.Context = mm.Contributes.Context
	m.Contributes.Panels = mm.Contributes.Panels
	m.Contributes.Advisors = mm.Contributes.Advisors
	return m
}

// MarketEntry 是市场目录里的一项（服务器 server/plugins_public.go 的 catalogEntry）。
type MarketEntry struct {
	ID          string         `json:"id"`
	Name        string         `json:"name"`
	Description string         `json:"description,omitempty"`
	Author      string         `json:"author"`
	Category    string         `json:"category"`
	Tier        string         `json:"tier"` // official | community
	Homepage    string         `json:"homepage,omitempty"`
	Repo        string         `json:"repo,omitempty"`
	Version     string         `json:"version"`
	Updated     time.Time      `json:"updated"`
	SHA256      string         `json:"sha256"`
	Size        int64          `json:"size"`
	Manifest    MarketManifest `json:"manifest"`
	Rating      struct {
		Avg   float64 `json:"avg"`
		Count int     `json:"count"`
	} `json:"rating"`
	Downloads int `json:"downloads"`
}

// MarketState 是界面看到的市场目录：Err 不空 = 这次没拿到新的，显示的是 FetchedAt 那次的。
type MarketState struct {
	Entries   []MarketEntry
	Blocked   map[string]string // 插件 id → 屏蔽原因
	FetchedAt time.Time
	Err       string
}

// marketCache 是 HIRO_HOME/plugins/market.json
type marketCache struct {
	ETag      string        `json:"etag,omitempty"`
	FetchedAt time.Time     `json:"fetched_at"`
	Plugins   []MarketEntry `json:"plugins"`
	Blocked   []struct {
		ID     string `json:"id"`
		Reason string `json:"reason"`
	} `json:"blocked"`
}

func (m *Manager) marketPath() string { return filepath.Join(m.dir(), "market.json") }

// loadMarketLocked：启动时读缓存（读不出就当没有）
func (m *Manager) loadMarketLocked() {
	var c marketCache
	readJSON(m.marketPath(), &c)
	m.market = c
}

// defaultBlockedReason 是服务器没写原因时的说明：命中屏蔽名单就一定要有非空原因，不然会被当成没屏蔽。
const defaultBlockedReason = "已被插件市场屏蔽（没写原因）"

func blockedReason(reason string) string {
	if strings.TrimSpace(reason) == "" {
		return defaultBlockedReason
	}
	return reason
}

func (m *Manager) marketBlockedLocked(id string) string {
	for _, b := range m.market.Blocked {
		if b.ID == id {
			return blockedReason(b.Reason)
		}
	}
	return ""
}

// Market 是当前的市场目录（可能是缓存）。
func (m *Manager) Market() MarketState {
	m.mu.Lock()
	defer m.mu.Unlock()
	st := MarketState{Entries: append([]MarketEntry(nil), m.market.Plugins...), Blocked: map[string]string{},
		FetchedAt: m.market.FetchedAt, Err: m.marketErr}
	for _, b := range m.market.Blocked {
		st.Blocked[b.ID] = blockedReason(b.Reason)
	}
	return st
}

// RefreshMarket 拉一次市场目录（带 If-None-Match）；成功落盘，屏蔽名单变了就重新核一遍已装插件。失败时保留缓存、记下原因。
// 整个「拉目录 → 发布」由 marketFetchMu 串起来（插件 tab 的刷新和每日检查更新可能同时调）：先发出的请求不会在后发的
// 已经发布之后再把旧目录写回去。网络请求期间不持有 m.mu。
func (m *Manager) RefreshMarket(ctx context.Context) error {
	m.marketFetchMu.Lock()
	defer m.marketFetchMu.Unlock()
	m.mu.Lock()
	etag := m.market.ETag
	m.mu.Unlock()
	c, notModified, err := m.fetcher().marketCatalog(ctx, marketAPI(), etag)
	m.mu.Lock()
	defer m.mu.Unlock()
	if err != nil {
		m.marketErr = err.Error()
		return err
	}
	m.marketErr = ""
	if notModified {
		m.market.FetchedAt = m.now()
	} else {
		c.FetchedAt = m.now()
		m.market = c
	}
	_ = writeJSON(m.marketPath(), m.market)
	m.initLocked()
	for id := range m.installed {
		m.reconcileLocked(id)
	}
	return nil
}

// marketCatalog：GET 目录；带 etag 时服务回 304 → notModified
func (f fetcher) marketCatalog(ctx context.Context, rawURL, etag string) (c marketCache, notModified bool, err error) {
	if !trustedMarketURL(rawURL) {
		return c, false, fmt.Errorf("市场地址 %q 不是 gakumas.wiki 的 https 地址", rawURL)
	}
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, rawURL, nil)
	if err != nil {
		return c, false, err
	}
	req.Header.Set("User-Agent", "hiro-console")
	req.Header.Set("Accept", "application/json")
	if etag != "" {
		req.Header.Set("If-None-Match", etag)
	}
	resp, err := f.marketClient(30 * time.Second).Do(req)
	if err != nil {
		return c, false, fmt.Errorf("连不上插件市场：%w", err)
	}
	defer resp.Body.Close()
	switch {
	case resp.StatusCode == http.StatusNotModified:
		return c, true, nil
	case resp.StatusCode/100 != 2:
		return c, false, fmt.Errorf("插件市场返回 %s", resp.Status)
	}
	b, err := io.ReadAll(io.LimitReader(resp.Body, 8<<20))
	if err != nil {
		return c, false, fmt.Errorf("目录下载中断：%w", err)
	}
	if err := json.Unmarshal(b, &c); err != nil {
		return c, false, fmt.Errorf("目录读不出来：%w", err)
	}
	c.ETag = resp.Header.Get("ETag")
	return c, false, nil
}

// MarketVersion 是详情里一个审核通过的版本。
type MarketVersion struct {
	Version  string    `json:"version"`
	Uploaded time.Time `json:"uploaded"`
	Notes    string    `json:"notes,omitempty"`
	Status   string    `json:"status,omitempty"`
}

// MarketDetail 是 GET /api/plugins/<id>：README 和审核通过的版本。
type MarketDetail struct {
	Readme   string          `json:"readme"`
	Versions []MarketVersion `json:"versions"`
}

// MarketDetail 拉一个插件的详情（插件 tab 右栏「说明」「版本」用）。
func (m *Manager) MarketDetail(ctx context.Context, id string) (MarketDetail, error) {
	var d MarketDetail
	b, err := m.fetcher().marketGet(ctx, marketAPI()+"/"+url.PathEscape(id), 4<<20)
	if err != nil {
		return d, err
	}
	if err := json.Unmarshal(b, &d); err != nil {
		return d, fmt.Errorf("详情读不出来：%w", err)
	}
	vs := d.Versions[:0]
	for _, v := range d.Versions {
		if v.Status == "" || v.Status == "approved" {
			vs = append(vs, v)
		}
	}
	d.Versions = vs
	return d, nil
}
