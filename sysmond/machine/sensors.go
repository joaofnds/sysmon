package machine

import (
	"strings"
)

// smcKey is a four-character SMC key, such as TB0T, packed big-endian.
type smcKey uint32

func keyOf(name string) smcKey {
	return smcKey(uint32(name[0])<<24 | uint32(name[1])<<16 | uint32(name[2])<<8 | uint32(name[3]))
}

func (k smcKey) String() string {
	return string([]byte{byte(k >> 24), byte(k >> 16), byte(k >> 8), byte(k)})
}

type sensor struct {
	key  smcKey
	part string
}

// The part of the Mac a temperature key measures, by its first two characters. Apple
// documents none of these. They come from how the keys group on Apple silicon Macs.
var partsByPrefix = map[string]string{
	"TC": "cpu", "Tp": "cpu", "Tf": "cpu", "Ts": "cpu", "Te": "cpu",
	"TR": "gpu", "Tg": "gpu",
	"TP": "soc",
	"TM": "memory", "Tm": "memory",
	"TH": "storage", "TN": "storage", "TS": "storage",
	"TA": "ambient", "Ta": "ambient", "TF": "ambient",
	"TD": "display",
	"TV": "vrm",
	"TB": "board",
	"TW": "wireless",
}

func sensors(keys []smcKey) []sensor {
	found := make([]sensor, 0, len(keys))
	for _, k := range keys {
		part, ok := partsByPrefix[k.String()[:2]]
		if !ok {
			part = "other"
		}
		found = append(found, sensor{key: k, part: part})
	}
	return found
}

type fan struct {
	key    smcKey
	number int
}

// fans picks the current speed of each fan, the keys named F<n>Ac, out of the SMC's
// float keys that start with F.
func fans(keys []smcKey) []fan {
	var found []fan
	for _, k := range keys {
		name := k.String()
		digit := name[1]
		if digit < '0' || digit > '9' || !strings.HasSuffix(name, "Ac") {
			continue
		}
		found = append(found, fan{key: k, number: int(digit - '0')})
	}
	return found
}
