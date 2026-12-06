// Package kit 是初星助手原生界面的设计 token 和公用件（设计稿 §4，画板 B「初星舞台」）。
package kit

import "github.com/egoist/mygo/ui"

// 颜色（§4 的表）。
var (
	Bg         = ui.Hex("#FFFBF6") // 主区底（奶油白）
	CardBg     = ui.Hex("#FFFFFF") // 卡片底
	Side       = ui.Hex("#FBF0E3") // 侧栏、侧边面板底
	Surface2   = ui.Hex("#FFF4E8") // 代码块、选中行
	Line       = ui.Hex("#EFDFCB")
	LineStr    = ui.Hex("#E2C9AA")
	Ink        = ui.Hex("#2A1C10")
	Ink2       = ui.Hex("#574332") // 11-30 加深（原 #6E5846），和 Ink3 拉开层级
	Ink3       = ui.Hex("#76624F") // 11-30 加深（原 #A08B78 在奶油底上 3.2:1、侧栏 2.9:1），各底色都 ≥ 4.5
	Primary_   = ui.Hex("#C3500F") // 主按钮底（11-30 用户定加深：原 #EE6A1F 上白字 3.13:1，现在 4.69:1 过 AA）；品牌亮橙 Brand 仍用在色点、描边、浅底
	OnPrim     = ui.Hex("#FFFFFF")
	Brand      = ui.Hex("#EE6A1F") // 运行中、「现在」、算法
	BrandT     = ui.Hex("#FFE8D6") // 也是用户气泡底
	Warn       = ui.Hex("#EE6A1F") // 确认卡描边
	WarnT      = ui.Hex("#FFF1E6")
	WarnInk    = ui.Hex("#9A3F0B")
	Good       = ui.Hex("#2E9E5B")          // 色点、图形；字用 GoodInk
	GoodT      = ui.RGBA(46, 158, 91, 0.12) // 插件来源标签的浅底
	Bad        = ui.Hex("#D23B3B")          // 色点、描边；字用 BadInk
	BadT       = ui.Hex("#FDECEC")
	BadLine    = ui.RGBA(210, 59, 59, 0.35) // 出错提示块的描边
	ShadowWarm = ui.RGBA(120, 60, 10, 0.06) // 大卡的暖色淡阴影
	FrameBg    = ui.Hex("#1E1510")          // 游戏画面横屏时上下留的边
	Blue       = ui.Hex("#3C82F0")          // 色点；字用 BlueInk
	BlueT      = ui.RGBA(60, 130, 240, 0.12)
	Vo         = ui.Hex("#F0508C")
	Da         = ui.Hex("#3C82F0")
	Vi         = ui.Hex("#E8B400")
)

// 当字色用的深色（11-30 界面美化：亮橙 / 绿 / 红 / 蓝当字在浅底上只有 2.6–4.2:1，不到 AA）。
// 亮色只给色点、描边、填充；写字一律用这几个（每种浅底上都 ≥ 4.5）。
var (
	BrandInk = WarnInk           // 橙系字：运行中、算法、选中项、链接
	GoodInk  = ui.Hex("#1F6E3F") // 完成、已连接（11-30 #264 审查再加深：原 #237845 叠在侧栏底上的绿标签里 4.29:1）
	BadInk   = ui.Hex("#B42323") // 出错、失败
	BlueInk  = ui.Hex("#0F58CC") // LLM（同上，原 #1161DF 4.32:1）
)

// 圆角。
const (
	R8  float32 = 8
	R12 float32 = 12
	R16 float32 = 16
	R20 float32 = 20
)

// 字号。
const (
	FBody  float32 = 14
	FSmall float32 = 13
	FNote  float32 = 12
	FTag   float32 = 11
)

// 确认卡头的渐变。
var (
	ConfirmHeadFrom = ui.Hex("#FFE3CC")
	ConfirmHeadTo   = ui.Hex("#FFF6EE")
)

// Hair 是 0.5 px 的线宽。
const Hair float32 = 0.5

// Mono 是等宽字体族（系统等宽）。
const Mono = "monospace"

// Theme 把 mygo 的主题换成初星助手的颜色（控件默认色跟着走）。
func Theme(t ui.Theme) ui.Theme {
	t.Background, t.Surface, t.Border = Bg, Surface2, Line
	t.SurfaceHover, t.SurfacePressed = ui.Hex("#FBEBDA"), ui.Hex("#F6E0C8")
	t.Text, t.TextMuted = Ink, Ink3
	t.Accent, t.AccentHover, t.AccentPressed, t.AccentText = Primary_, ui.Hex("#B8480A"), ui.Hex("#A9420A"), OnPrim
	t.Selection = ui.RGBA(238, 106, 31, 0.22)
	t.Danger, t.Warning, t.Success = Bad, Warn, Good
	return t
}
