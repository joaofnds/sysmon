package machine

// driverID is the I/O Registry entry ID of a block storage driver, which stays the same
// for as long as its disk stays attached.
type driverID uint64

// diskTotal sums the counters of every disk into totals that never shrink. A disk image
// that is ejected takes its counters with it, which would make the sum of the attached
// disks fall and read as a counter reset.
type diskTotal struct {
	total    disk
	previous map[driverID]disk
}

// record adds what each disk did since the previous record, all of it for a disk not seen
// before, and returns the totals. A counter that shrank adds nothing and counts on from
// its smaller value.
func (t *diskTotal) record(drivers map[driverID]disk) disk {
	for id, now := range drivers {
		t.total = t.total.plus(now.since(t.previous[id]))
	}

	t.previous = drivers
	return t.total
}

func (d disk) since(before disk) disk {
	return disk{
		readBytes: grown(d.readBytes, before.readBytes), writtenBytes: grown(d.writtenBytes, before.writtenBytes),
		reads: grown(d.reads, before.reads), writes: grown(d.writes, before.writes),
		readSeconds: grown(d.readSeconds, before.readSeconds), writeSeconds: grown(d.writeSeconds, before.writeSeconds),
		readErrors: grown(d.readErrors, before.readErrors), writeErrors: grown(d.writeErrors, before.writeErrors),
	}
}

func (d disk) plus(o disk) disk {
	return disk{
		readBytes: d.readBytes + o.readBytes, writtenBytes: d.writtenBytes + o.writtenBytes,
		reads: d.reads + o.reads, writes: d.writes + o.writes,
		readSeconds: d.readSeconds + o.readSeconds, writeSeconds: d.writeSeconds + o.writeSeconds,
		readErrors: d.readErrors + o.readErrors, writeErrors: d.writeErrors + o.writeErrors,
	}
}

func grown(now, before float64) float64 {
	return max(now-before, 0)
}
