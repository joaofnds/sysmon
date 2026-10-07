package machine

import (
	"errors"
	"reflect"
	"testing"
)

// fakeSMC answers the keys it holds, has no value for the rest, and fails the call that
// reads its broken key, as an SMC does whose connection breaks.
type fakeSMC struct {
	values map[smcKey]float64
	broken smcKey
}

var _ keyReader = fakeSMC{}

func (f fakeSMC) float(key smcKey) (float64, bool, error) {
	if key == f.broken {
		return 0, false, errBroken
	}
	v, ok := f.values[key]
	return v, ok, nil
}

func TestReadSMC(t *testing.T) {
	board := sensor{key: keyOf("TB0T"), part: "board"}
	fan1 := fan{key: keyOf("F1Ac"), number: 1}

	values := map[smcKey]float64{systemPowerKey: 36.5, board.key: 30.25, fan1.key: 1200}

	t.Run("reads the system power, each temperature and each fan", func(t *testing.T) {
		smc := fakeSMC{values: values}

		got, err := readSMC(smc, []sensor{board}, []fan{fan1})

		want := &smcReading{
			systemWatts: 36.5, hasSystemPower: true,
			temperatures: []temperature{{sensor: board, celsius: 30.25}},
			fans:         []fanSpeed{{fan: fan1, rpm: 1200}},
		}
		if err != nil || !reflect.DeepEqual(got, want) {
			t.Fatalf("got %+v and %v, want %+v", got, err, want)
		}
	})

	t.Run("when the SMC has no value for a key", func(t *testing.T) {
		t.Run("leaves that key out and reads the rest", func(t *testing.T) {
			smc := fakeSMC{values: map[smcKey]float64{board.key: 30.25}}

			got, err := readSMC(smc, []sensor{board}, []fan{fan1})

			want := &smcReading{temperatures: []temperature{{sensor: board, celsius: 30.25}}}
			if err != nil || !reflect.DeepEqual(got, want) {
				t.Fatalf("got %+v and %v, want %+v", got, err, want)
			}
		})
	})

	t.Run("when a sensor reads zero", func(t *testing.T) {
		t.Run("leaves it out", func(t *testing.T) {
			smc := fakeSMC{values: map[smcKey]float64{systemPowerKey: 36.5, board.key: 0}}

			got, err := readSMC(smc, []sensor{board}, nil)

			want := &smcReading{systemWatts: 36.5, hasSystemPower: true}
			if err != nil || !reflect.DeepEqual(got, want) {
				t.Fatalf("got %+v and %v, want %+v", got, err, want)
			}
		})
	})

	t.Run("when a call to the SMC fails", func(t *testing.T) {
		for _, key := range []smcKey{systemPowerKey, board.key, fan1.key} {
			t.Run("fails when it reads "+key.String(), func(t *testing.T) {
				smc := fakeSMC{values: values, broken: key}

				got, err := readSMC(smc, []sensor{board}, []fan{fan1})

				if !errors.Is(err, errBroken) || got != nil {
					t.Fatalf("got %+v and %v, want no reading and %v", got, err, errBroken)
				}
			})
		}
	})
}
