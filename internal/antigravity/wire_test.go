package antigravity

import "testing"

func TestWirePrimitives(t *testing.T) {
	if got := varint(128); string(got) != string([]byte{0x80, 0x01}) {
		t.Fatalf("varint(128)=%x", got)
	}
	if got := fieldVarint(1, 14); string(got) != string([]byte{0x08, 0x0e}) {
		t.Fatalf("fieldVarint=%x", got)
	}
	if got := fieldBytes(2, []byte("abc")); string(got) != string([]byte{0x12, 0x03, 'a', 'b', 'c'}) {
		t.Fatalf("fieldBytes=%x", got)
	}
}
