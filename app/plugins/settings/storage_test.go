package settings

import (
	"errors"
	"image/color"
	"strings"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"

	"github.com/matto49/hiro-gakumas-hero/app/kit"
	"github.com/matto49/hiro-gakumas-hero/app/plugins/plugintest"
)

const storageJSON = `{"home": "C:/hiro", "total": 1100000000,
 "categories": [{"id": "shots", "bytes": 1000000000}, {"id": "logs", "bytes": 43000000}, {"id": "cache", "bytes": 33000000},
  {"id": "review", "bytes": 4700000}, {"id": "record", "bytes": 8000000}, {"id": "other", "bytes": 6000000}],
 "jobs": [
  {"id": "20261127-222020-b1cd", "kind": "hajime", "state": "done", "summary": "接着打进行中的「初」培育（刷回忆）", "started_at": 1795836020, "ended_at": 1795837757,
   "running": false, "resumable": false, "shots": 496000000, "shot_count": 2059, "record": 4000000, "review": 2400000, "total": 502400000},
  {"id": "20261127-015201-5608", "kind": "hif", "state": "failed", "summary": "开一局 H.I.F", "started_at": 1795780000, "ended_at": 1795781000,
   "running": false, "resumable": true, "shots": 1300000, "shot_count": 40, "record": 200000, "review": 0, "total": 1500000},
  {"id": "20261127-184747-202e", "kind": "daily", "state": "done", "summary": "领日常奖励", "started_at": 1795823000, "ended_at": 1795823400,
   "running": false, "resumable": false, "shots": 3200000, "shot_count": 16, "record": 10000, "review": 0, "total": 3210000}]}`

func storageTester(t *testing.T) (*fake, *plugintest.Host, *ui.Tester) {
	t.Helper()
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	p := New(f.deps()).Plugin()
	h := plugintest.New(map[string]string{
		"storage usage":  storageJSON,
		"storage delete": `{"freed": 497000000, "deleted": ["20261127-222020-b1cd"], "kept_record": [], "skipped": []}`,
	})
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "storage") }), 820, 4000)
	tt.Frame()
	tt.Frame()
	return f, h, tt
}

// 用户 11-28：看得到占了多少、都是什么。
func TestStorageShowsTotalsAndJobs(t *testing.T) {
	_, _, tt := storageTester(t)
	for _, s := range []string{"一共占了", "1.10 GB", "对局截图", "1.00 GB", "运行日志", "对局记录", "能接着打", "2059 张截图", "502 MB", "截图不保存 · 日志 30 天 · 上限 2 GB"} {
		if !tt.HasText(s) {
			t.Errorf("没有 %q", s)
		}
	}
}

// 勾一局 → 只删截图 → 确认框 → 删除：调 storage delete，删完重读。
func TestStorageDeleteShotsAsksFirst(t *testing.T) {
	_, h, tt := storageTester(t)
	if _, ok := tt.AccessByRole(ui.RoleButton, "只删截图"); ok || !tt.HasText("勾选要清理的局") {
		t.Fatal("没勾时不画操作条，写一句提示")
	}
	a, ok := tt.AccessByRole(ui.RoleCheckBox, "选中 11-27 22:20 接着打进行中的「初」培育（刷回忆）")
	if !ok {
		t.Fatal("没有勾选框")
	}
	tt.ClickAt(a.Bounds.X+a.Bounds.W/2, a.Bounds.Y+a.Bounds.H/2)
	tt.Frame()
	if !tt.HasText("已选 1 项") {
		t.Fatal("没选上")
	}
	if err := plugintest.ClickButton(tt, "只删截图"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !tt.HasText("删掉 1 项的截图？") || h.Called("storage delete") {
		t.Fatal("要先弹确认框")
	}
	if err := plugintest.ClickButton(tt, "删除"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	var got string
	for _, c := range h.Calls {
		if strings.HasPrefix(strings.Join(c, " "), "storage delete") {
			got = strings.Join(c, " ")
		}
	}
	if got != "storage delete --jobs 20261127-222020-b1cd --what shots" {
		t.Errorf("调的是 %q", got)
	}
	if !tt.HasText("删好了，腾出 497 MB") {
		t.Error("没说删了多少")
	}
}

// 「保存什么」改了就存进 settings.json（Python 端读 shots / daily_shots / log_days / storage_cap）。
func TestStoragePrefsSave(t *testing.T) {
	f, _, tt := storageTester(t)
	if tt.HasText("全部保存（开发用）") {
		t.Fatal("设置缺省收起")
	}
	if err := plugintest.ClickButton(tt, "自动保存与清理设置 · 截图不保存 · 日志 30 天 · 上限 2 GB"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if err := tt.Click("全部保存（开发用）"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if f.s.Shots != "all" || f.s.DailyShots != "" || f.s.ErrorShotsOff {
		t.Errorf("存的是 %+v", f.s)
	}
	if err := tt.Click("截图不保存时，停机、出错还是留下最后 30 张画面（约 8 MB，查问题用）"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !f.s.ErrorShotsOff {
		t.Error("出错留画面没关掉")
	}
}

func TestSizeText(t *testing.T) {
	for b, want := range map[int64]string{0: "—", 900: "1 KB", 260_000: "0.3 MB", 43_000_000: "43 MB", 1_095_233_110: "1.10 GB"} {
		if got := SizeText(b); got != want {
			t.Errorf("%d → %q，要 %q", b, got, want)
		}
	}
}

// CodeRabbit #215：读占用的途中任务开始 / 结束了，这次读回来的作废，下一帧重读。
func TestStorageReloadWhenJobChangesDuringLoad(t *testing.T) {
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	s := New(f.deps())
	h := plugintest.New(map[string]string{"storage usage": storageJSON})
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { s.panel(c, h, "storage") }), 820, 4000)
	tt.Frame()
	st := &s.storage
	st.loading = true // 假装还在读
	h.Live = "20261129-000000-abcd"
	tt.Frame()
	if !st.stale || st.data == nil {
		t.Fatalf("读的途中任务变了：要记过期、先留着旧数据（stale=%v）", st.stale)
	}
	st.loading = false
	s.loadStorage(h) // 读完：过期的这份丢掉
	if st.stale || st.data != nil {
		t.Fatalf("过期的结果要丢掉（stale=%v data=%v）", st.stale, st.data != nil)
	}
	tt.Frame()
	if st.data == nil {
		t.Fatal("下一帧要重读")
	}
}

// CodeRabbit #215：勾了培育的一局再切到「日常」：之前勾的清掉，不会被看不见地一起删。
func TestStorageKindSwitchClearsSelection(t *testing.T) {
	_, _, tt := storageTester(t)
	a, ok := tt.AccessByRole(ui.RoleCheckBox, "选中 11-27 22:20 接着打进行中的「初」培育（刷回忆）")
	if !ok {
		t.Fatal("没有勾选框")
	}
	tt.ClickAt(a.Bounds.X+a.Bounds.W/2, a.Bounds.Y+a.Bounds.H/2)
	tt.Frame()
	if !tt.HasText("已选 1 项") {
		t.Fatal("没选上")
	}
	if err := tt.Click("日常"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if tt.HasText("已选 1 项") {
		t.Error("换了分类还留着之前勾的")
	}
}

// 11-30 critique：总量卡里唯一的主按钮「清理 7 天前的截图」：选上 7 天前的局、走同一个确认框；没有 7 天前的就不画。
func TestStorageCleanOldFromTotals(t *testing.T) {
	_, h, tt := storageTester(t)
	h.At = time.Unix(1795837757, 0).Add(3 * 24 * time.Hour) // 三局都不到 7 天：不画
	tt.Frame()
	for _, x := range tt.AccessAll() {
		if x.Role == ui.RoleButton && strings.HasPrefix(x.Name, "清理 7 天前的截图") {
			t.Fatalf("没有 7 天前的局时不画：%q", x.Name)
		}
	}
	h.At = time.Unix(1795837757, 0).Add(8 * 24 * time.Hour) // 三局都超过 7 天
	tt.Frame()
	var btn string
	for _, x := range tt.AccessAll() {
		if x.Role == ui.RoleButton && strings.HasPrefix(x.Name, "清理 7 天前的截图") {
			btn = x.Name
		}
	}
	if btn == "" {
		t.Fatalf("要有「清理 7 天前的截图」：%q", tt.Texts())
	}
	b, _ := tt.AccessByRole(ui.RoleButton, btn)
	if cat, ok := tt.Find("对局记录"); !ok || b.Bounds.Y > cat.Y { // 放在总量旁边，不压在分类说明下面（改后 critique P1）
		t.Errorf("主按钮要在分类说明上面：%v %v", b.Bounds, cat)
	}
	if err := plugintest.ClickButton(tt, btn); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	if !tt.HasText("删掉 3 项的截图？") || !tt.HasText("不进回收站") || h.Called("storage delete") {
		t.Fatalf("先弹确认框、写清删了不能恢复：%q", tt.Texts())
	}
	if err := plugintest.ClickButton(tt, "删除"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	var got string
	for _, c := range h.Calls {
		if strings.HasPrefix(strings.Join(c, " "), "storage delete") {
			got = strings.Join(c, " ")
		}
	}
	if !strings.Contains(got, "--what shots") || strings.Count(got, "20261127-") != 3 {
		t.Errorf("清理 7 天前的截图：%q", got)
	}
}

// #275 复核：在跑的局不算「7 天前的」。
func TestOldJobsSkipRunning(t *testing.T) {
	d := &storageData{Jobs: []storageJob{
		{ID: "old", StartedAt: 1795000000, Total: 10, Shots: 8},
		{ID: "run", StartedAt: 1795000000, Total: 10, Shots: 8, Running: true},
	}}
	h := plugintest.New(nil)
	h.At = time.Unix(1795000000, 0).Add(30 * 24 * time.Hour)
	ids, shots := oldJobs(h, d, 0)
	if !ids["old"] || ids["run"] || shots != 8 {
		t.Errorf("在跑的局不选：%v %d", ids, shots)
	}
}

// #275 复核：总量占比条上真的画出彩色分段（原来色块高度是 0，条上一片空白）。
func TestStorageBarShowsSegments(t *testing.T) {
	_, _, tt := storageTester(t)
	r, ok := tt.Find("放在 C:/hiro")
	if !ok {
		t.Fatalf("没有路径行：%q", tt.Texts())
	}
	img := tt.Image()
	sc := float32(img.Bounds().Dx()) / 820
	same := func(x, y int, want ui.Color) bool {
		c := color.RGBAModel.Convert(img.At(x, y)).(color.RGBA)
		return c.R == want.R && c.G == want.G && c.B == want.B
	}
	left, row := int((r.X+60)*sc), -1 // 截图占了九成，条的左段是品牌橙
	for y := int((r.Y + r.H) * sc); y < int((r.Y+r.H+40)*sc) && row < 0; y++ {
		if same(left, y, kit.Brand) {
			row = y
		}
	}
	if row < 0 {
		t.Fatal("占比条左段没有截图的颜色")
	}
	// 同一行往右扫：截图后面要接着日志（Vi，约 4%）——不撑满时只有底色、没有别的分段
	for x := left; x < img.Bounds().Dx(); x++ {
		if same(x, row, kit.Vi) {
			return
		}
	}
	t.Error("占比条右段没有日志的颜色")
}

// 数据目录可配置（设计稿 2026-12-07-data-dir-setting-design.md 2.2）：存储空间页「数据目录 · 更改…」。

type moveFake struct {
	picked   string
	pickErr  error
	moveErr  error
	movedTo  string
	switches int
}

func moveTester(t *testing.T, live string, mf *moveFake) (*plugintest.Host, *ui.Tester) {
	t.Helper()
	f := &fake{s: Settings{Provider: "deepseek", WizardDone: true}, secrets: map[string]string{}, ready: true}
	d := f.deps()
	d.PickFolder = func() (string, error) { return mf.picked, mf.pickErr }
	d.SwitchHome = func(dest string) error {
		mf.switches++
		mf.movedTo = dest
		return mf.moveErr
	}
	p := New(d).Plugin()
	h := plugintest.New(map[string]string{"storage usage": strings.Replace(storageJSON, `"total"`, `"free": 52000000000, "total"`, 1)})
	h.Live = live
	tt := ui.NewTester(plugintest.PanelView(func(c *ui.Context) { p.Panel(c, h, "storage") }), 820, 4000)
	tt.Frame()
	tt.Frame()
	return h, tt
}

func TestStorageShowsDataDirAndFreeSpace(t *testing.T) {
	_, tt := moveTester(t, "", &moveFake{})
	for _, s := range []string{"数据目录", "C:/hiro", "所在盘还剩 52.00 GB"} {
		if !tt.HasText(s) {
			t.Errorf("没有 %q", s)
		}
	}
	if a, ok := tt.AccessByRole(ui.RoleButton, "更改数据目录…"); !ok || a.Disabled {
		t.Fatal("没有可点的「更改数据目录…」")
	}
}

func TestStorageMoveDisabledWhileJobRuns(t *testing.T) {
	_, tt := moveTester(t, "20261207-1", &moveFake{})
	if a, ok := tt.AccessByRole(ui.RoleButton, "更改数据目录…"); !ok || !a.Disabled {
		t.Fatal("有任务在跑时要灰掉")
	}
	if !tt.HasText("有任务在跑，结束后才能换") {
		t.Fatal("要写为什么不能点")
	}
}

// 12-08 用户定：换数据目录只改路径、不复制。确认卡要讲清楚旧数据留在原处，不再有「搬完删除旧目录」。
func TestStorageSwitchAsksThenSwitches(t *testing.T) {
	mf := &moveFake{picked: "D:/Games/初星助手数据"}
	_, tt := moveTester(t, "", mf)
	if err := plugintest.ClickButton(tt, "更改数据目录…"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if mf.switches != 0 || !tt.HasText("改用 D:/Games/初星助手数据 存放数据？") {
		t.Fatalf("选完文件夹要先问：%q", tt.Texts())
	}
	joined := strings.Join(tt.Texts(), "\n")
	if !strings.Contains(joined, "不会复制") || !strings.Contains(joined, "C:/hiro") || !strings.Contains(joined, "除了 src 以外") ||
		!strings.Contains(joined, "本来就是初星助手的数据") {
		t.Fatalf("要写清楚不复制、旧数据留在哪：%q", joined)
	}
	if _, ok := tt.AccessByRole(ui.RoleCheckBox, "搬完删除旧目录"); ok {
		t.Fatal("不再有删除旧目录的选项")
	}
	if err := plugintest.ClickButton(tt, "改用这里并重启"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if mf.switches != 1 || mf.movedTo != "D:/Games/初星助手数据" {
		t.Fatalf("参数不对：%+v", mf)
	}
}

func TestStorageSwitchFailureShowsReason(t *testing.T) {
	mf := &moveFake{picked: "D:/x", moveErr: errors.New("D:/x 写不进去")}
	_, tt := moveTester(t, "", mf)
	_ = plugintest.ClickButton(tt, "更改数据目录…")
	tt.Frame()
	tt.Frame()
	if err := plugintest.ClickButton(tt, "改用这里并重启"); err != nil {
		t.Fatal(err)
	}
	tt.Frame()
	tt.Frame()
	if !tt.HasText("没换成") || !tt.HasText("D:/x 写不进去") {
		t.Fatalf("要写原因：%q", tt.Texts())
	}
}

func TestStorageMoveCancelledPickDoesNothing(t *testing.T) {
	mf := &moveFake{picked: ""}
	_, tt := moveTester(t, "", mf)
	_ = plugintest.ClickButton(tt, "更改数据目录…")
	tt.Frame()
	tt.Frame()
	if tt.HasText("改用这里并重启") || mf.switches != 0 {
		t.Fatal("取消选文件夹：什么都不做")
	}
}
