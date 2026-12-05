package kit

import (
	"bytes"
	"go/ast"
	"go/parser"
	"go/printer"
	"go/token"
	"io/fs"
	"math"
	"path/filepath"
	"strings"
	"testing"
	"time"

	"github.com/egoist/mygo/ui"
)

func lum(c ui.Color) float64 {
	f := func(v uint8) float64 {
		x := float64(v) / 255
		if x <= 0.03928 {
			return x / 12.92
		}
		return math.Pow((x+0.055)/1.055, 2.4)
	}
	return 0.2126*f(c.R) + 0.7152*f(c.G) + 0.0722*f(c.B)
}

func contrast(a, b ui.Color) float64 {
	la, lb := lum(a), lum(b)
	if la < lb {
		la, lb = lb, la
	}
	return (la + 0.05) / (lb + 0.05)
}

// 11-30 界面美化：写字用的颜色在每种浅底上都要过 WCAG AA（4.5:1）。改色板时这里会红。
func TestTextColorsMeetAA(t *testing.T) {
	inks := map[string]ui.Color{"Ink": Ink, "Ink2": Ink2, "Ink3": Ink3, "BrandInk": BrandInk, "WarnInk": WarnInk, "GoodInk": GoodInk, "BadInk": BadInk, "BlueInk": BlueInk}
	bgs := map[string]ui.Color{"Bg": Bg, "CardBg": CardBg, "Side": Side, "Surface2": Surface2, "BrandT": BrandT, "WarnT": WarnT, "BadT": BadT}
	for _, under := range []struct {
		name string
		c    ui.Color
	}{{"CardBg", CardBg}, {"Bg", Bg}, {"Side", Side}, {"Surface2", Surface2}} { // 绿 / 蓝标签半透明，叠在哪种底上都要过（对话右侧面板是 Side，#264 审查）
		bgs["GoodT/"+under.name] = GoodT.Over(under.c)
		bgs["BlueT/"+under.name] = BlueT.Over(under.c)
	}
	// 主按钮白字（11-30 用户定加深主按钮色）
	if r := contrast(OnPrim, Primary_); r < 4.5 {
		t.Errorf("主按钮白字 %.2f:1，不到 4.5", r)
	}
	for in, ic := range inks {
		for bn, bc := range bgs {
			if r := contrast(ic, bc); r < 4.5 {
				t.Errorf("%s 在 %s 上 %.2f:1，不到 4.5", in, bn, r)
			}
		}
	}
	// 层级：Ink2、Ink3 要分得开
	if r := contrast(Ink2, Ink3); r < 1.4 {
		t.Errorf("Ink2 / Ink3 太接近：%.2f", r)
	}
}

// 亮色当字时自动换深色；色点仍用亮色。
func TestInkOf(t *testing.T) {
	for _, c := range []struct{ in, want ui.Color }{{Brand, BrandInk}, {Good, GoodInk}, {Bad, BadInk}, {Blue, BlueInk}, {Ink2, Ink2}} {
		if InkOf(c.in) != c.want {
			t.Errorf("InkOf(%v) = %v，要 %v", c.in, InkOf(c.in), c.want)
		}
	}
}

func TestEmptyStateAndCalloutNextSteps(t *testing.T) {
	got := ""
	tt := ui.NewTester(func(c *ui.Context) {
		ui.Column(c).Children(func() {
			EmptyState(c, "es", "还没有编成方案", "先在上面选一张偶像卡", Act{Label: "生成方案", Do: func() { got = "gen" }})
			Callout(c, "co", CalloutBad, "没读到用量", "用量记录读不出来：文件被占用", false, Act{Label: "再读一次", Do: func() { got = "retry" }})
		})
	}, 600, 400)
	tt.Frame()
	for _, s := range []string{"还没有编成方案", "先在上面选一张偶像卡", "没读到用量", "用量记录读不出来：文件被占用"} {
		if !tt.HasText(s) {
			t.Errorf("没有 %q：%q", s, tt.Texts())
		}
	}
	if err := tt.Click("生成方案"); err != nil {
		t.Fatal(err)
	}
	if got != "gen" {
		t.Errorf("空状态的下一步：%q", got)
	}
	if err := tt.Click("再读一次"); err != nil {
		t.Fatal(err)
	}
	if got != "retry" {
		t.Errorf("出错的下一步：%q", got)
	}
}

// 折叠时标题后面写摘要，点开显示内容、摘要不再重复。
func TestDisclosureSummary(t *testing.T) {
	open := false
	tt := ui.NewTester(func(c *ui.Context) {
		Disclosure(c, "ds", "考试出牌", "全部搜索", &open, func() { ui.Text(c, "里面的选项") })
	}, 600, 300)
	tt.Frame()
	if !tt.HasText("考试出牌 · 全部搜索") || tt.HasText("里面的选项") {
		t.Fatalf("收起：%q", tt.Texts())
	}
	if err := tt.Click("考试出牌 · 全部搜索"); err != nil {
		t.Fatal(err)
	}
	for i := 0; i < 30; i++ {
		tt.Frame()
	}
	if !open || !tt.HasText("里面的选项") {
		t.Errorf("点开：%v %q", open, tt.Texts())
	}
}

// 灰掉的主按钮点不了，字照样读得清（不靠半透明）。
func TestPrimaryOff(t *testing.T) {
	n := 0
	tt := ui.NewTester(func(c *ui.Context) {
		ui.Column(c).Children(func() {
			if PrimaryOff(c, "开始", true).Clicked() {
				n++
			}
			Loading(c, "正在读最近几局…")
		})
	}, 400, 200)
	tt.Frame()
	_ = tt.Click("开始")
	if n != 0 {
		t.Error("灰掉的不能点")
	}
	if !tt.HasText("正在读最近几局…") {
		t.Errorf("加载中：%q", tt.Texts())
	}
	if r := contrast(Ink2, Surface2); r < 4.5 {
		t.Errorf("灰按钮字 %.2f", r)
	}
}

// kit 外的字色只能是写字用的深色（kit.Ink / Ink2 / Ink3 / *Ink / OnPrim / CardBg）或 kit.InkOf(…)（#264 审查：原来只抓直接写的
// TextColor(kit.Good)，变量绕一道（rarityColor、col、fg…）改回亮色抓不到）。图标（ui.Icon 链上的）是图形，不算字；
// 确实要用别的颜色写字的，写进 textColorOK 并写明理由。
var textColorOK = map[string]string{
	"plugins/cockpit/status.go stageChip col": "阶段条圆点里的 ✓ / !：实心色点上的白色记号，是图形不是正文",
}

func TestNoBrightTextColorOutsideKit(t *testing.T) {
	inkOK := func(e ast.Expr) bool {
		switch x := e.(type) {
		case *ast.SelectorExpr:
			if id, ok := x.X.(*ast.Ident); ok && id.Name == "kit" {
				n := x.Sel.Name
				return n == "Ink" || n == "Ink2" || n == "Ink3" || n == "OnPrim" || n == "CardBg" || strings.HasSuffix(n, "Ink")
			}
		case *ast.CallExpr:
			if sel, ok := x.Fun.(*ast.SelectorExpr); ok {
				if id, ok := sel.X.(*ast.Ident); ok && id.Name == "kit" && sel.Sel.Name == "InkOf" {
					return true
				}
			}
		}
		return false
	}
	// root 是方法链最前面的那个调用（ui.Icon(c, …).FontSize(…).TextColor(…) → "ui.Icon"）
	root := func(e ast.Expr) string {
		for {
			call, ok := e.(*ast.CallExpr)
			if !ok {
				return ""
			}
			sel, ok := call.Fun.(*ast.SelectorExpr)
			if !ok {
				return ""
			}
			if id, ok := sel.X.(*ast.Ident); ok {
				return id.Name + "." + sel.Sel.Name
			}
			e = sel.X
		}
	}
	used := map[string]bool{}
	fset := token.NewFileSet()
	err := filepath.WalkDir("..", func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() && (d.Name() == "kit" || d.Name() == "build" || strings.HasPrefix(d.Name(), ".")) && path != ".." {
			return filepath.SkipDir
		}
		if d.IsDir() || !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return nil
		}
		f, err := parser.ParseFile(fset, path, nil, 0)
		if err != nil {
			return err
		}
		rel := filepath.ToSlash(strings.TrimPrefix(path, "../"))
		for _, decl := range f.Decls {
			fn, ok := decl.(*ast.FuncDecl)
			if !ok || fn.Body == nil {
				continue
			}
			ast.Inspect(fn.Body, func(n ast.Node) bool {
				call, ok := n.(*ast.CallExpr)
				if !ok || len(call.Args) != 1 {
					return true
				}
				sel, ok := call.Fun.(*ast.SelectorExpr)
				if !ok || sel.Sel.Name != "TextColor" || root(sel.X) == "ui.Icon" || inkOK(call.Args[0]) {
					return true
				}
				var arg strings.Builder
				_ = printer.Fprint(&arg, fset, call.Args[0])
				key := rel + " " + fn.Name.Name + " " + arg.String()
				if textColorOK[key] != "" {
					used[key] = true
					return true
				}
				t.Errorf("%s 字色要用深色或 kit.InkOf(…)：TextColor(%s)（%s）", fset.Position(call.Pos()), arg.String(), key)
				return true
			})
		}
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
	for k := range textColorOK {
		if !used[k] {
			t.Errorf("豁免 %q 已经没用了，删掉", k)
		}
	}
}

// 「减少动态效果」时 Loading 不转圈（#264 审查）：连画两帧，开了的两帧一样，没开的会动。
func TestLoadingReduceMotion(t *testing.T) {
	frames := func(reduce bool) (a, b []byte) {
		tt := ui.NewTesterWith(func(c *ui.Context) { Loading(c, "正在读…") }, 300, 80, ui.TesterOptions{Preferences: ui.Preferences{ReduceMotion: reduce}})
		tt.Frame()
		a = append([]byte{}, tt.Image().Pix...)
		tt.Advance(300 * time.Millisecond)
		tt.Frame()
		return a, tt.Image().Pix
	}
	if a, b := frames(true); !bytes.Equal(a, b) {
		t.Error("减少动态效果时不该动")
	}
	if a, b := frames(false); bytes.Equal(a, b) {
		t.Error("没开时应该在转（这条用来确认上面的比较有效）")
	}
}

// 提示块的图标：信息和不认识的 kind 用星形（不用叹号），注意 / 出错用叹号，做完用对勾（#264 审查）。
func TestCalloutStyle(t *testing.T) {
	for _, c := range []struct {
		kind string
		ic   *ui.SVG
		bg   ui.Color
	}{
		{CalloutInfo, IcSparkles, Surface2},
		{"zzz", IcSparkles, Surface2},
		{"", IcSparkles, Surface2},
		{CalloutWarn, IcAlert, WarnT},
		{CalloutBad, IcAlert, BadT},
		{CalloutGood, IcCheck, GoodT},
	} {
		bg, _, ic, _ := calloutStyle(c.kind)
		if ic != c.ic || bg != c.bg {
			t.Errorf("%q：图标 / 底色不对", c.kind)
		}
	}
}

// 摘要太长时折叠头最多两行、省略（#264 审查）。
func TestDisclosureLongSummaryEllipsis(t *testing.T) {
	open := false
	long := "考试出牌 · " + strings.Repeat("全部搜索、按预演期望选、出错退回规则", 6)
	tt := ui.NewTester(func(c *ui.Context) {
		ui.Column(c).Width(240).Children(func() {
			Disclosure(c, "ds", "考试出牌", strings.TrimPrefix(long, "考试出牌 · "), &open, func() {})
			ui.Text(c, "一行").FontSize(FSmall).FontWeight(600)
		})
	}, 400, 400)
	tt.Frame()
	one, _ := tt.Find("一行")
	r, ok := tt.Find(long)
	if !ok {
		t.Fatalf("没有摘要：%q", tt.Texts())
	}
	if r.H > 2.5*one.H+2*S2 { // Find 到的是折叠头整行（上下各 S2 内边距）；两行约 43，不省略时 135
		t.Errorf("摘要要最多两行：高 %v（一行 %v）", r.H, one.H)
	}
}

// 提示块正文能选中复制（出错原因要能贴给别人，#266 审查）：三击选中整段，Cmd+C 进剪贴板。
func TestCalloutBodySelectable(t *testing.T) {
	const body = "领礼物后 60 秒没回到首页"
	tt := ui.NewTester(func(c *ui.Context) {
		Callout(c, "co", CalloutBad, "出错原因", body, false)
	}, 500, 200)
	tt.Frame()
	r, ok := tt.Find(body)
	if !ok {
		t.Fatalf("没有正文：%q", tt.Texts())
	}
	x, y := r.X+r.W/2, r.Y+r.H/2
	for i := 0; i < 3; i++ {
		tt.ClickAt(x, y)
	}
	tt.Key(ui.Cmd, ui.KeyC)
	if got := tt.Clipboard(); got != body {
		t.Errorf("正文要能选中复制：剪贴板 %q", got)
	}
}

// 11-30 界面美化收尾：kit 外不写数字字号、数字间距和颜色（字号走 F*、间距走 S*、图标走 Icon*、颜色走 kit 色表），
// 免得一处处又长回来。0 不算（不是魔法数）。
func TestNoLiteralSizesOrColorsOutsideKit(t *testing.T) {
	sized := map[string]bool{"FontSize": true, "Padding": true, "Gap": true, "GapX": true, "GapY": true, "Margin": true}
	literal := func(e ast.Expr) bool {
		if u, ok := e.(*ast.UnaryExpr); ok {
			e = u.X
		}
		lit, ok := e.(*ast.BasicLit)
		return ok && (lit.Kind == token.INT || lit.Kind == token.FLOAT) && strings.Trim(lit.Value, "0.") != ""
	}
	fset := token.NewFileSet()
	err := filepath.WalkDir("..", func(path string, d fs.DirEntry, err error) error {
		if err != nil {
			return err
		}
		if d.IsDir() && (d.Name() == "kit" || d.Name() == "build" || d.Name() == "scripts" || strings.HasPrefix(d.Name(), ".")) && path != ".." {
			return filepath.SkipDir
		}
		if d.IsDir() || !strings.HasSuffix(path, ".go") || strings.HasSuffix(path, "_test.go") {
			return nil
		}
		f, err := parser.ParseFile(fset, path, nil, 0)
		if err != nil {
			return err
		}
		ast.Inspect(f, func(n ast.Node) bool {
			call, ok := n.(*ast.CallExpr)
			if !ok {
				return true
			}
			sel, ok := call.Fun.(*ast.SelectorExpr)
			if !ok {
				return true
			}
			if id, ok := sel.X.(*ast.Ident); ok && id.Name == "ui" && (sel.Sel.Name == "Hex" || sel.Sel.Name == "RGB" || sel.Sel.Name == "RGBA") {
				t.Errorf("%s 颜色要用 kit 色表：ui.%s(…)", fset.Position(call.Pos()), sel.Sel.Name)
				return true
			}
			if !sized[sel.Sel.Name] {
				return true
			}
			for _, a := range call.Args {
				if literal(a) {
					t.Errorf("%s %s 里写了数字，要用 kit 的档位（F* / S* / Icon*）", fset.Position(call.Pos()), sel.Sel.Name)
					break
				}
			}
			return true
		})
		return nil
	})
	if err != nil {
		t.Fatal(err)
	}
}
