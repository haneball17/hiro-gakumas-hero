package settings

// 「设置 · 存储空间」（用户 11-28，原型见设计画布 Storage 画板）：一共占了多少、按种类分；保存什么（截图 / 日常截图 / 日志 / 总量上限）；
// 按任务看，勾选后只删截图或整局删掉（先弹确认框）；清缓存。数据和删除都走工具层 hiro storage …。

import (
	"context"
	"fmt"
	"strings"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/labels"
	"github.com/matto49/hiro-gakumas-hero/app/plugin"
)

type storageCat struct {
	ID    string `json:"id"`
	Bytes int64  `json:"bytes"`
}

type storageJob struct {
	ID        string   `json:"id"`
	Kind      string   `json:"kind"`
	State     string   `json:"state"`
	Summary   string   `json:"summary"`
	StartedAt float64  `json:"started_at"`
	EndedAt   *float64 `json:"ended_at"`
	Running   bool     `json:"running"`
	Resumable bool     `json:"resumable"`
	Shots     int64    `json:"shots"`
	ShotCount int      `json:"shot_count"`
	Record    int64    `json:"record"`
	Review    int64    `json:"review"`
	Total     int64    `json:"total"`
}

type storageData struct {
	Home       string       `json:"home"`
	Free       int64        `json:"free"` // 数据目录所在盘还剩多少（0 = 读不到）
	Total      int64        `json:"total"`
	Categories []storageCat `json:"categories"`
	Jobs       []storageJob `json:"jobs"`
}

// storageState 是存储空间页的状态（S 里一份）。
type storageState struct {
	data    *storageData
	loading bool
	err     string
	sel     map[string]bool
	kind    int
	ask     string // "shots" / "all"：确认框开着
	askOpen bool
	busy    bool
	note    string
	saveErr string // 「保存什么」没存上的原因
	live    string // 上次画的时候在跑的任务：变了（任务开始 / 结束）就重读占用
	stale   bool   // 读占用的途中任务开始 / 结束了：这次读回来的作废，再读一次（CodeRabbit #215）
	// 换数据目录（设计 2026-12-07 2.2，12-08 改为只改路径）：movePick 是选好的新位置（非空 = 确认卡开着）
	movePick string
	moveBusy bool
	moveErr  string
	prefs    bool // 「自动保存与清理设置」展开了（缺省收起：来这页多半是要腾空间，11-30 critique）
}

// storageCats 是每类的名字、说明、标签、颜色（顺序同工具层；颜色取 kit 的色板，只做色块不写字）。
var storageCats = map[string]struct {
	name, what, tag string
	color           ui.Color
	del             bool
}{
	"shots":  {"对局截图", "培育和日常每一步的画面。复盘页看画面用，平时用不到", "可以删", kit.Brand, true},
	"logs":   {"运行日志", "每局的文字日志，查问题用", "按天数自动删", kit.Vi, true},
	"cache":  {"缓存", "识别用的索引，删了下次用到时重建", "可以清", kit.Blue, true},
	"review": {"复盘页", "每局打完生成的网页，删了能从对局记录重新生成", "可以删", kit.Vo, true},
	"record": {"对局记录", "每步的决策、考试记忆、分数、刷回忆结果。续打和成绩要用", "整局删时才删", kit.Good, false},
	"other":  {"资料库和设置", "扫描结果、编成方案、设置", "不删", kit.LineStr, false},
}

// SizeText 是字节数的白话（GB 两位小数，MB 取整，小的写 KB）。
func SizeText(b int64) string {
	switch {
	case b >= 1_000_000_000:
		return fmt.Sprintf("%.2f GB", float64(b)/1e9)
	case b >= 10_000_000:
		return fmt.Sprintf("%d MB", (b+500_000)/1_000_000)
	case b >= 100_000:
		return fmt.Sprintf("%.1f MB", float64(b)/1e6)
	case b > 0:
		return fmt.Sprintf("%d KB", (b+999)/1000)
	}
	return "—"
}

// jobWhen 是任务编号里的时间（20261127-222020-b1cd → 11-27 22:20）。
func jobWhen(id string) string {
	if t, err := time.ParseInLocation("20060102-150405", id[:min(15, len(id))], time.Local); err == nil {
		return t.Format("01-02 15:04")
	}
	return id
}

var storageKinds = []string{"全部", "培育", "日常", "扫描"}

func kindGroup(kind string) int {
	switch {
	case labels.Plays(kind):
		return 1
	case kind == "daily":
		return 2
	}
	return 3
}

func (s *S) loadStorage(h plugin.Host) {
	st := &s.storage
	if st.loading {
		return
	}
	st.loading = true
	h.Go(func() func() {
		var d storageData
		err := h.Call(context.Background(), []string{"storage", "usage"}).Decode(&d)
		return func() {
			st.loading = false
			if st.stale {
				st.stale, st.data = false, nil
				return
			}
			if err != nil {
				st.err = err.Error()
				return
			}
			st.err, st.data = "", &d
		}
	})
}

func (s *S) storageRun(h plugin.Host, args []string, done string) {
	st := &s.storage
	st.busy = true
	h.Go(func() func() {
		var r struct {
			Freed      int64    `json:"freed"`
			KeptRecord []string `json:"kept_record"`
			Skipped    []string `json:"skipped"`
			Partial    []string `json:"partial"`
		}
		err := h.Call(context.Background(), args).Decode(&r)
		return func() {
			st.busy = false
			if err != nil {
				st.note = "没删成：" + err.Error()
			} else {
				st.note = done + "，腾出 " + SizeText(r.Freed)
				if len(r.KeptRecord) > 0 {
					st.note += fmt.Sprintf("；%d 局还能接着打，只删了截图", len(r.KeptRecord))
				}
				if len(r.Skipped) > 0 {
					st.note += fmt.Sprintf("；%d 个在跑的没动", len(r.Skipped))
				}
				if len(r.Partial) > 0 {
					st.note += fmt.Sprintf("；%d 项有文件删不掉（可能正被别的程序打开），关掉后再删一次", len(r.Partial))
				}
			}
			st.sel = map[string]bool{}
			st.data = nil
			s.loadStorage(h)
		}
	})
}

// storagePanel 是「存储空间」那一页。
func (s *S) storagePanel(c *ui.Context, h plugin.Host) {
	st := &s.storage
	if st.sel == nil {
		st.sel = map[string]bool{}
	}
	if live := h.LiveJob(); live != st.live { // 任务开始 / 结束：占用和「在跑」都变了，重读
		st.live = live
		if st.loading {
			st.stale = true
		} else {
			st.data = nil
		}
	}
	if st.data == nil && st.err == "" {
		s.loadStorage(h)
	}
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Children(func() {
		ui.Text(c, "存储空间").FontSize(kit.FHead).FontWeight(650).TextColor(kit.Ink).Grow(1)
		if kit.Ghost(c.Key("storage-reload"), "刷新").Disabled(st.loading).Clicked() {
			st.data = nil
		}
	})
	if st.err != "" {
		kit.Callout(c, "storage-err", kit.CalloutBad, "读不到占用", st.err, false, kit.Act{Label: "再读一次", Do: func() { st.err = "" }})
		return
	}
	d := st.data
	if d == nil {
		kit.Loading(c, "正在算占了多少…")
		return
	}
	// 顺序（11-30 critique：来这页多半是硬盘快满了，腾空间的动作原来被设置挡在下面）：总量 + 一键清理 → 按任务看 → 设置（收起）
	s.storageTotals(c, h, d)
	s.storageJobs(c, h, d)
	kit.Disclosure(c, "storage-prefs", "自动保存与清理设置", s.storagePrefsSummary(), &st.prefs, func() {
		ui.Column(c).Gap(kit.S3).Padding(kit.S2, 0, 0, 0).Children(func() { s.storagePrefs(c) })
	})
	s.storageHome(c, h, d)
	kit.Section(c, "其他")
	cache := int64(0)
	for _, x := range d.Categories {
		if x.ID == "cache" {
			cache = x.Bytes
		}
	}
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Key("storage-cache").Children(func() {
		ui.Column(c).Gap(kit.S0).Grow(1).Basis(220).Children(func() {
			ui.Text(c, "缓存 · "+SizeText(cache)).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
			ui.Text(c, "识别用的索引，删了下次用到时重建").FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
		})
		if kit.Secondary(c, "清缓存").Key("storage-clear-cache").Disabled(st.busy || cache == 0 || h.LiveJob() != "").Clicked() {
			s.storageRun(h, []string{"storage", "clear-cache"}, "缓存清掉了")
		}
	})
	kit.Note(c, "资料库、扫描结果、设置、编成方案不在这里删。")
}

// storageHome 是「数据目录」一节：在哪、所在盘还剩多少、更改…（选文件夹 → 确认卡 → 记下新位置、重启；不复制数据）。
func (s *S) storageHome(c *ui.Context, h plugin.Host, d *storageData) {
	st := &s.storage
	kit.Section(c, "数据目录")
	if s.d.SwitchHome == nil || s.d.PickFolder == nil {
		ui.Text(c, d.Home).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap().Selectable()
		return
	}
	live := h.LiveJob() != "" || h.Pending()
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Key("storage-home").Children(func() {
		ui.Column(c).Gap(kit.S0).Grow(1).Basis(260).Children(func() {
			ui.Text(c, d.Home).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).Wrap().Selectable()
			if d.Free > 0 {
				ui.Text(c, "所在盘还剩 "+SizeText(d.Free)).FontSize(kit.FNote).FontWeight(600).TextColor(kit.Ink2)
			}
			ui.Text(c, "资料库、对局记录、截图、运行环境都放在这里").FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
		})
		if kit.Secondary(c, "更改数据目录…").Key("storage-move").Disabled(live || st.moveBusy || st.movePick != "").Clicked() {
			st.moveErr = ""
			h.Go(func() func() {
				dir, err := s.d.PickFolder()
				return func() {
					if err != nil {
						st.moveErr = err.Error()
						return
					}
					st.movePick = dir
				}
			})
		}
	})
	if live {
		kit.Note(c, "有任务在跑，结束后才能换。")
	}
	if st.moveErr != "" {
		kit.Callout(c, "storage-move-err", kit.CalloutBad, "没换成", st.moveErr, false, kit.Act{Label: "知道了", Do: func() { st.moveErr = "" }})
	}
	if st.movePick == "" {
		return
	}
	kit.Card(c).Key("storage-move-ask").Children(func() {
		ui.Column(c).Gap(kit.S2).Children(func() {
			ui.Text(c, "改用 "+st.movePick+" 存放数据？").FontSize(kit.FSmall).FontWeight(650).TextColor(kit.Ink).Wrap()
			ui.Text(c, "只改位置，不会复制现有数据：资料库、对局记录、设置都还留在 "+d.Home+"。"+
				"新文件夹是空的话，重启后要重新准备运行环境、重新设置；要带上现有数据，先关掉初星助手，把里面除了 src 以外的东西都拷过去（src 是运行环境，换了位置要重新准备），再选拷过去的那个文件夹。"+
				"选的文件夹里本来就是初星助手的数据（以前用过的目录、自己拷过去的）就直接用它；里面是别的东西时，会用它下面的「初星助手数据」。").FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
			ui.Row(c).Gap(kit.S2).Children(func() {
				if kit.Primary(c, "改用这里并重启").Key("storage-move-go").Disabled(st.moveBusy || live).Clicked() {
					dest := st.movePick
					st.moveBusy = true
					h.Go(func() func() {
						err := s.d.SwitchHome(dest)
						return func() {
							st.moveBusy = false
							if err != nil {
								st.moveErr, st.movePick = err.Error(), ""
							}
						}
					})
				}
				if kit.Ghost(c.Key("storage-move-cancel"), "取消").Disabled(st.moveBusy).Clicked() {
					st.movePick = ""
				}
			})
		})
	})
}

// oldJobs 是 7 天前结束、不在跑、还占着地方的局（kind 是「按任务看」的分类，0 = 全部）；shots 是能腾出的截图 + 复盘页大小。
func oldJobs(h plugin.Host, d *storageData, kind int) (ids map[string]bool, shots int64) {
	cut := float64(h.Now().Add(-7 * 24 * time.Hour).Unix())
	ids = map[string]bool{}
	for _, j := range d.Jobs {
		end := j.StartedAt
		if j.EndedAt != nil {
			end = *j.EndedAt
		}
		// 只选当前分类里看得到的（筛「日常」时不连带选上培育，CodeRabbit #215）
		if !j.Running && end < cut && j.Total > 0 && (kind == 0 || kindGroup(j.Kind) == kind) {
			ids[j.ID] = true
			shots += j.Shots + j.Review
		}
	}
	return ids, shots
}

func (s *S) storageTotals(c *ui.Context, h plugin.Host, d *storageData) {
	st := &s.storage
	kit.Card(c).Key("storage-total").Children(func() {
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Children(func() {
			ui.Text(c, "一共占了").FontSize(kit.FNote).FontWeight(600).TextColor(kit.Ink2)
			ui.Text(c, SizeText(d.Total)).FontSize(kit.FTitle).FontWeight(700).TextColor(kit.Ink)
			ui.Spacer(c)
			// 这页唯一的主按钮：清理 7 天前的截图（选上那些局、走同一个确认框，11-30 critique）；放在总量旁边，不压在分类说明下面（改后 critique P1）
			if ids, shots := oldJobs(h, d, 0); shots > 0 {
				if kit.Primary(c, "清理 7 天前的截图（约 "+SizeText(shots)+"）").Key("storage-clean-old").Disabled(st.busy).Clicked() && !st.busy {
					st.kind, st.sel, st.ask, st.askOpen = 0, ids, "shots", true
				}
			}
		})
		ui.Text(c, "放在 "+d.Home).FontSize(kit.FNote).TextColor(kit.Ink3).Wrap().Selectable()
		if d.Total > 0 {
			ui.Row(c).Height(12).Radius(kit.R8).Clip().Background(kit.Surface2).Margin(kit.S2, 0).
				Label("各类内容占的比例").Children(func() {
				for _, x := range d.Categories {
					if x.Bytes*400 < d.Total { // 不到 0.25% 的不画（画出来也看不见）
						continue
					}
					// FillHeight：不撑满时色块高度是 0，条上看不到彩色分段（#275 复核）
					ui.Box(c).Key("bar-" + x.ID).Grow(float32(x.Bytes) / float32(d.Total)).Basis(0).FillHeight().Background(storageCats[x.ID].color)
				}
			})
		}
		for _, x := range d.Categories {
			m := storageCats[x.ID]
			fg, bg := kit.Ink2, kit.Surface2
			if m.del {
				fg, bg = kit.WarnInk, kit.WarnT
			}
			ui.Row(c).Gap(kit.S3).AlignItems(ui.Start).Padding(kit.S1, 0).Key("cat-" + x.ID).Children(func() {
				ui.Box(c).Width(kit.S4).Height(kit.S4).Radius(kit.S1).Margin(kit.S0, 0, 0, 0).Background(m.color)
				ui.Column(c).Gap(kit.S0).Grow(1).Shrink(1).Children(func() {
					ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Children(func() {
						ui.Text(c, m.name).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink)
						kit.Tag(c, m.tag, fg, bg)
					})
					ui.Text(c, m.what).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
				})
				ui.Text(c, SizeText(x.Bytes)).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).SingleLine()
			})
		}
	})
}

// storagePrefsSummary 是「自动保存与清理设置」收起时的一行（「截图不保存 · 日志 30 天 · 上限 2 GB」）。
func (s *S) storagePrefsSummary() string {
	cur := s.d.Settings()
	shots := []string{"截图不保存", "截图留 7 天", "截图全保存"}[choiceIndex(cur.Shots, shotChoices, 0)]
	logs := []string{"日志 7 天", "日志 30 天", "日志一直留"}[choiceIndex(cur.LogDays, []string{"7", "", "0"}, 1)]
	capv := []string{"上限 1 GB", "上限 2 GB", "上限 5 GB", "上限 10 GB", "上限 20 GB", "不自动清理"}[choiceIndex(cur.StorageCap, []string{"1", "", "5", "10", "20", "0"}, 1)]
	return shots + " · " + logs + " · " + capv
}

var shotChoices = []string{"off", "7d", "all"}

var shotNotes = []string{
	"正常打完的局只存对局记录（文字，很小）：续打、成绩、复盘页的分数和决策照常有，复盘页没有画面；出错 / 被停下的局按下面的勾选留最后 30 张画面。",
	"7 天前的截图每天自动删；对局记录不删。",
	"每一步都存画面，一局初约 400–500 MB。开发、查识别问题时用。",
}

func choiceIndex(v string, choices []string, def int) int {
	for i, x := range choices {
		if x == v {
			return i
		}
	}
	return def
}

// storagePrefs 是「保存什么」。改了只影响之后开的任务；日志天数和总量上限在每个任务结束时、开服务时按新的清理。
func (s *S) storagePrefs(c *ui.Context) {
	cur := s.d.Settings()
	st := cur
	shots := choiceIndex(cur.Shots, shotChoices, 0)
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Key("shots").Children(func() {
		ui.Text(c, "对局截图").FontSize(kit.FSmall).TextColor(kit.Ink2)
		ui.Segmented(c, &shots, "不保存（缺省）", "保留最近 7 天", "全部保存（开发用）")
	})
	kit.Note(c, shotNotes[shots])
	keepErr := !cur.ErrorShotsOff
	ui.Row(c).Key("error-shots").Children(func() {
		ui.Checkbox(c, &keepErr, "截图不保存时，停机、出错还是留下最后 30 张画面（约 8 MB，查问题用）")
	})
	daily := choiceIndex(cur.DailyShots, shotChoices, 0)
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Key("daily-shots").Children(func() {
		ui.Text(c, "日常截图").FontSize(kit.FSmall).TextColor(kit.Ink2)
		ui.Segmented(c, &daily, "不保存（缺省）", "保留最近 7 天", "全部保存")
	})
	logOpts := []string{"7 天", "30 天", "一直留着"}
	logVals := []string{"7", "", "0"}
	logSel := logOpts[choiceIndex(cur.LogDays, logVals, 1)]
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Key("log-days").Children(func() {
		ui.Text(c, "运行日志保留").FontSize(kit.FSmall).TextColor(kit.Ink2)
		ui.Select(c, &logSel, logOpts).Label("运行日志保留")
	})
	capOpts := []string{"1 GB", "2 GB（缺省）", "5 GB", "10 GB", "20 GB", "不自动清理"}
	capVals := []string{"1", "", "5", "10", "20", "0"}
	capSel := capOpts[choiceIndex(cur.StorageCap, capVals, 1)]
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Key("storage-cap").Children(func() {
		ui.Text(c, "自动清理上限").FontSize(kit.FSmall).TextColor(kit.Ink2)
		ui.Select(c, &capSel, capOpts).Label("自动清理上限")
	})
	kit.Note(c, "总占用超过上限时，从最旧的局开始删截图，直到降到上限以下（用户 11-29）。对局记录、复盘页、正在跑的局不会被自动删。")

	st.Shots = shotChoices[shots]
	if st.Shots == "off" {
		st.Shots = ""
	}
	st.DailyShots = shotChoices[daily]
	if st.DailyShots == "off" {
		st.DailyShots = ""
	}
	st.ErrorShotsOff = !keepErr
	for i, o := range logOpts {
		if o == logSel {
			st.LogDays = logVals[i]
		}
	}
	for i, o := range capOpts {
		if o == capSel {
			st.StorageCap = capVals[i]
		}
	}
	if st.Shots != cur.Shots || st.DailyShots != cur.DailyShots || st.ErrorShotsOff != cur.ErrorShotsOff ||
		st.LogDays != cur.LogDays || st.StorageCap != cur.StorageCap {
		if err := s.d.Save(st, ""); err != nil {
			s.storage.saveErr = err.Error()
		} else {
			s.storage.saveErr = ""
		}
	}
	if e := s.storage.saveErr; e != "" {
		ui.Text(c, "设置没存上："+e+"。再改一次会重新保存。").FontSize(kit.FNote).TextColor(kit.BadInk).Wrap()
	}
}

func (s *S) storageJobs(c *ui.Context, h plugin.Host, d *storageData) {
	st := &s.storage
	kit.Section(c, "按任务看")
	ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Key("storage-filter").Children(func() {
		before := st.kind
		ui.Segmented(c, &st.kind, storageKinds...)
		if st.kind != before {
			// 换了分类：清掉之前勾的，不然看不见的那一类也会被「整局删掉」一起删（确认框只显示数量；CodeRabbit #215）
			st.sel = map[string]bool{}
		}
		if kit.Ghost(c.Key("storage-old"), "只选 7 天前的").Clicked() { // 主按钮在上面的总量卡里，这里降成小按钮
			st.sel, _ = oldJobs(h, d, st.kind)
		}
	})
	shown := 0
	for _, j := range d.Jobs {
		if st.kind != 0 && kindGroup(j.Kind) != st.kind {
			continue
		}
		shown++
		s.storageRow(c, j)
	}
	if shown == 0 {
		kit.Note(c, "没有这一类的任务。")
	}
	var n int
	var shots, total int64
	locked := 0
	for _, j := range d.Jobs {
		if st.sel[j.ID] {
			n++
			shots += j.Shots + j.Review
			total += j.Total
			if j.Resumable || j.Running {
				locked++
			}
		}
	}
	if n == 0 { // 没勾时不画操作条（两个灰按钮占位置还点不了，11-30 critique）
		kit.Note(c, "勾选要清理的局，再选「只删截图」或「整局删掉」。")
	} else {
		ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Wrap().Padding(kit.S3, kit.S3).Radius(kit.R8).Background(kit.Side).Key("storage-bar").Children(func() {
			ui.Text(c, fmt.Sprintf("已选 %d 项 · 截图 %s · 合计 %s", n, SizeText(shots), SizeText(total))).FontSize(kit.FSmall).TextColor(kit.Ink).Grow(1)
			if kit.Secondary(c, "只删截图").Key("storage-del-shots").Disabled(n == 0 || st.busy).Clicked() {
				st.ask, st.askOpen = "shots", true
			}
			if kit.Secondary(c, "整局删掉").Key("storage-del-all").Disabled(n == 0 || st.busy).TextColor(kit.BadInk).Clicked() {
				st.ask, st.askOpen = "all", true
			}
		})
	}
	if st.note != "" {
		kit.Note(c, st.note)
	}
	kit.Note(c, "「只删截图」：复盘页的画面没了，分数、每步的决策、刷回忆结果都还在。「整局删掉」：这局在历史里也没了。正在跑的不动，能接着打的局只删截图（续打要用对局记录）。")

	if st.askOpen {
		title := fmt.Sprintf("删掉 %d 项的截图？", n)
		msg := "会删掉截图和复盘页，共 " + SizeText(shots) + "。分数、每步决策、刷回忆结果都还在。"
		if st.ask == "all" {
			title = fmt.Sprintf("整局删掉 %d 项？", n)
			msg = "会删掉这些局的截图、复盘页和对局记录，共 " + SizeText(total) + "。历史里也不再显示。"
			if locked > 0 {
				msg += fmt.Sprintf("其中 %d 局在跑或还能接着打：只删截图，对局记录留着。", locked)
			}
		}
		msg += "删了不能恢复，不进回收站。"
		if ui.AlertDialog(c, &st.askOpen, title, msg, "取消", "删除") == 1 {
			var ids []string
			for _, j := range d.Jobs {
				if st.sel[j.ID] {
					ids = append(ids, j.ID)
				}
			}
			what := st.ask
			st.askOpen = false
			s.storageRun(h, []string{"storage", "delete", "--jobs", strings.Join(ids, ","), "--what", what}, "删好了")
		}
	}
}

func (s *S) storageRow(c *ui.Context, j storageJob) {
	st := &s.storage
	on := st.sel[j.ID]
	row := ui.Row(c).Gap(kit.S3).AlignItems(ui.Center).Padding(kit.S2, kit.S1).Radius(kit.R8).Key("job-" + j.ID)
	if on {
		row = row.Background(kit.Surface2)
	}
	row.Children(func() {
		ui.CheckboxBase(c, &on).Label("选中 " + jobWhen(j.ID) + " " + labels.Title(j.Summary)).Children(func() {
			box := ui.Box(c).Width(18).Height(18).Radius(5).Border(1.5, kit.LineStr).Background(kit.CardBg).Center()
			if on {
				box = box.Background(kit.Primary_).BorderColor(kit.Primary_) // 和主按钮、向导当前步同色：白 ✓ 过 AA（#264 审查）
			}
			box.Children(func() {
				if on {
					ui.Icon(c, kit.IcCheck).Size(12, 12).TextColor(kit.OnPrim)
				}
			})
		})
		ui.Column(c).Gap(kit.S0).Grow(1).Shrink(1).Basis(160).Children(func() {
			ui.Row(c).Gap(kit.S2).AlignItems(ui.Center).Wrap().Children(func() {
				ui.Text(c, labels.Title(j.Summary)).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).MaxLines(1).Ellipsis("…").Shrink(1)
				switch {
				case j.Running:
					kit.Tag(c, "正在跑", kit.Brand, kit.BrandT)
				case j.Resumable:
					kit.Tag(c, "能接着打", kit.Blue, kit.BlueT)
				}
			})
			sub := jobWhen(j.ID)
			if sl := labels.StateOf(j.Kind, j.State); sl != "" {
				sub += " · " + sl
			}
			if j.ShotCount > 0 {
				sub += fmt.Sprintf(" · %d 张截图 %s", j.ShotCount, SizeText(j.Shots))
			}
			if j.Review > 0 {
				sub += " · 复盘页 " + SizeText(j.Review)
			}
			ui.Text(c, sub).FontSize(kit.FNote).TextColor(kit.Ink2).Wrap()
		})
		ui.Text(c, SizeText(j.Total)).FontSize(kit.FSmall).FontWeight(600).TextColor(kit.Ink).SingleLine()
	})
	if on != st.sel[j.ID] {
		st.sel[j.ID] = on
	}
}
