package antigravity

import (
	"encoding/binary"
	"time"
)

// The summary protobuf schema is native AGY storage. These writers deliberately
// emit only the stable fields observed in AGY 1.5.20 native conversations; unknown
// future fields are neither invented nor stripped from existing rows.
func protoKey(out []byte, field, wire int) []byte {
	var key [binary.MaxVarintLen64]byte
	n := binary.PutUvarint(key[:], uint64(field<<3|wire))
	return append(out, key[:n]...)
}
func protoVarint(out []byte, field int, value uint64) []byte {
	out = protoKey(out, field, 0)
	var buf [binary.MaxVarintLen64]byte
	n := binary.PutUvarint(buf[:], value)
	return append(out, buf[:n]...)
}
func protoBytes(out []byte, field int, value []byte) []byte {
	out = protoKey(out, field, 2)
	var buf [binary.MaxVarintLen64]byte
	n := binary.PutUvarint(buf[:], uint64(len(value)))
	out = append(out, buf[:n]...)
	return append(out, value...)
}
func protoString(out []byte, field int, value string) []byte {
	return protoBytes(out, field, []byte(value))
}

func protoTimestamp(at time.Time) []byte {
	at = at.UTC()
	out := protoVarint(nil, 1, uint64(at.Unix()))
	if at.Nanosecond() != 0 {
		out = protoVarint(out, 2, uint64(at.Nanosecond()))
	}
	return out
}

func workspaceProto(workspaceURI string) []byte {
	out := protoString(nil, 1, workspaceURI)
	// Native records carry an empty submessage at field 3. Preserve that shape.
	return protoBytes(out, 3, nil)
}

func trackedWorkspaceProto(workspaceURI, conversationID, projectID, trajectoryID string, created time.Time) []byte {
	out := protoBytes(nil, 1, workspaceProto(workspaceURI))
	out = protoBytes(out, 2, protoTimestamp(created))
	out = protoString(out, 3, trajectoryID)
	out = protoString(out, 6, conversationID)
	out = protoString(out, 7, workspaceURI)
	out = protoString(out, 18, projectID)
	out = protoVarint(out, 25, 2)
	return out
}

func rawSummaryProto(preview string, stepCount int, modified, created, lastUser time.Time, trajectoryID, workspaceURI string, trackedWorkspace []byte, lastUserIndex int) []byte {
	out := protoString(nil, 1, preview)
	out = protoVarint(out, 2, uint64(stepCount))
	out = protoBytes(out, 3, protoTimestamp(modified))
	out = protoString(out, 4, trajectoryID)
	out = protoVarint(out, 5, 1)
	out = protoBytes(out, 7, protoTimestamp(created))
	out = protoBytes(out, 9, workspaceProto(workspaceURI))
	out = protoBytes(out, 10, protoTimestamp(lastUser))
	// Native summaries carry an empty field 15.
	out = protoBytes(out, 15, nil)
	if lastUserIndex >= 0 {
		out = protoVarint(out, 16, uint64(lastUserIndex))
	}
	out = protoBytes(out, 17, trackedWorkspace)
	out = protoVarint(out, 22, 4)
	out = protoVarint(out, 28, 4)
	return out
}
