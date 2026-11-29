package extplugin

import (
	"fmt"
	"regexp"
	"strconv"
	"strings"
)

// 最小的语义化版本（插件更新第 3 版第 1 条）：P1 版本体系做好以后换成它的实现。
// 写法 1.2.3 / v1.2.3 / 1.2.3-rc.10；预发布小于正式版，预发布各段按数字或字典序比（rc.10 大于 rc.9）。
// 「+」后面的构建信息不参与比较。

type semver struct {
	major, minor, patch int
	pre                 []string
}

func parseSemver(s string) (semver, bool) {
	s = strings.TrimPrefix(strings.TrimSpace(s), "v")
	if i := strings.IndexByte(s, '+'); i >= 0 {
		s = s[:i]
	}
	core, pre, hasPre := strings.Cut(s, "-")
	parts := strings.Split(core, ".")
	if len(parts) != 3 {
		return semver{}, false
	}
	var n [3]int
	for i, p := range parts {
		v, err := strconv.Atoi(p)
		if err != nil || v < 0 || p == "" || (len(p) > 1 && p[0] == '0') {
			return semver{}, false
		}
		n[i] = v
	}
	v := semver{major: n[0], minor: n[1], patch: n[2]}
	if hasPre {
		if pre == "" {
			return semver{}, false
		}
		v.pre = strings.Split(pre, ".")
		for _, id := range v.pre {
			if id == "" {
				return semver{}, false
			}
		}
	}
	return v, true
}

func (a semver) compare(b semver) int {
	for _, d := range [3]int{a.major - b.major, a.minor - b.minor, a.patch - b.patch} {
		if d != 0 {
			return sign(d)
		}
	}
	switch {
	case len(a.pre) == 0 && len(b.pre) == 0:
		return 0
	case len(a.pre) == 0:
		return 1
	case len(b.pre) == 0:
		return -1
	}
	for i := 0; i < len(a.pre) && i < len(b.pre); i++ {
		x, y := a.pre[i], b.pre[i]
		xn, xerr := strconv.Atoi(x)
		yn, yerr := strconv.Atoi(y)
		switch {
		case xerr == nil && yerr == nil:
			if xn != yn {
				return sign(xn - yn)
			}
		case xerr == nil: // 纯数字的段比字母的小
			return -1
		case yerr == nil:
			return 1
		default:
			if c := strings.Compare(x, y); c != 0 {
				return c
			}
		}
	}
	return sign(len(a.pre) - len(b.pre))
}

func sign(d int) int {
	switch {
	case d < 0:
		return -1
	case d > 0:
		return 1
	}
	return 0
}

// CompareVersions 比两个版本号：a<b 为 -1，相等 0，a>b 为 1；有一个认不出时 ok=false。
func CompareVersions(a, b string) (int, bool) {
	va, ok1 := parseSemver(a)
	vb, ok2 := parseSemver(b)
	if !ok1 || !ok2 {
		return 0, false
	}
	return va.compare(vb), true
}

var opSpace = regexp.MustCompile(`([<>=]+)\s+`)

type requireCond struct {
	op string
	v  semver
}

// parseRequire 读 requires.hiro（如 ">=0.1.1"；可以用空格或逗号连几条，都要满足）。
func parseRequire(req string) ([]requireCond, error) {
	var out []requireCond
	req = opSpace.ReplaceAllString(req, "$1") // 「>= 0.1.1」也认
	for _, cond := range strings.FieldsFunc(req, func(r rune) bool { return r == ',' || r == ' ' }) {
		op, ver := splitOp(cond)
		v, ok := parseSemver(ver)
		if !ok || ver == "" {
			return nil, fmt.Errorf("插件要求的初星助手版本写法不对：%q（要写成 \">=0.1.1\" 这样）", req)
		}
		out = append(out, requireCond{op, v})
	}
	return out, nil
}

// checkRequire 是 have（初星助手现在的版本）满不满足 req。
// req 空、have 空（开发构建）或认不出（自己编的包）都算满足；req 写错了算不满足，原因写进 error。
func checkRequire(req, have string) error {
	req = strings.TrimSpace(req)
	conds, err := parseRequire(req)
	if err != nil {
		return err
	}
	hv, ok := parseSemver(have)
	if len(conds) == 0 || !ok {
		return nil
	}
	for _, c := range conds {
		d := hv.compare(c.v)
		pass := false
		switch c.op {
		case ">=":
			pass = d >= 0
		case ">":
			pass = d > 0
		case "<=":
			pass = d <= 0
		case "<":
			pass = d < 0
		default: // = / == / 不写
			pass = d == 0
		}
		if !pass {
			return fmt.Errorf("需要初星助手 %s，现在是 %s", prettyRequire(req), strings.TrimPrefix(strings.TrimSpace(have), "v"))
		}
	}
	return nil
}

func splitOp(cond string) (op, ver string) {
	for _, p := range []string{">=", "<=", "==", ">", "<", "="} {
		if strings.HasPrefix(cond, p) {
			return p, strings.TrimSpace(cond[len(p):])
		}
	}
	return "", cond
}

// prettyRequire 把 ">=0.3.0" 写成「≥ 0.3.0」给人看。
func prettyRequire(req string) string {
	r := strings.NewReplacer(">=", "≥ ", "<=", "≤ ", "==", "= ", ">", "> ", "<", "< ")
	return strings.Join(strings.Fields(r.Replace(req)), " ")
}
