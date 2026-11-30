package antigravity

func varint(value uint64) []byte {
	var out [10]byte
	i := 0
	for {
		b := byte(value & 0x7f)
		value >>= 7
		if value == 0 {
			out[i] = b
			return append([]byte(nil), out[:i+1]...)
		}
		out[i] = b | 0x80
		i++
	}
}

func fieldVarint(number int, value uint64) []byte {
	out := varint(uint64(number << 3))
	return append(out, varint(value)...)
}

func fieldBytes(number int, value []byte) []byte {
	out := varint(uint64(number<<3 | 2))
	out = append(out, varint(uint64(len(value)))...)
	return append(out, value...)
}

func fieldText(number int, value string) []byte { return fieldBytes(number, []byte(value)) }

type wireField struct {
	number int
	wire   int
	value  uint64
	bytes  []byte
}

func parseWire(data []byte) ([]wireField, error) {
	var fields []wireField
	for len(data) > 0 {
		tag, n := readVarint(data)
		if n == 0 {
			return nil, errInvalidWire
		}
		data = data[n:]
		number := int(tag >> 3)
		switch tag & 7 {
		case 0:
			value, n := readVarint(data)
			if n == 0 {
				return nil, errInvalidWire
			}
			fields = append(fields, wireField{number: number, wire: 0, value: value})
			data = data[n:]
		case 1:
			if len(data) < 8 {
				return nil, errInvalidWire
			}
			fields = append(fields, wireField{number: number, wire: 1, bytes: append([]byte(nil), data[:8]...)})
			data = data[8:]
		case 2:
			length, n := readVarint(data)
			if n == 0 || length > uint64(len(data)-n) {
				return nil, errInvalidWire
			}
			data = data[n:]
			fields = append(fields, wireField{number: number, wire: 2, bytes: append([]byte(nil), data[:length]...)})
			data = data[length:]
		case 5:
			if len(data) < 4 {
				return nil, errInvalidWire
			}
			fields = append(fields, wireField{number: number, wire: 5, bytes: append([]byte(nil), data[:4]...)})
			data = data[4:]
		default:
			return nil, errInvalidWire
		}
	}
	return fields, nil
}

func encodeWire(fields []wireField) []byte {
	var out []byte
	for _, field := range fields {
		switch field.wire {
		case 0:
			out = append(out, fieldVarint(field.number, field.value)...)
		case 1, 5:
			out = append(out, varint(uint64(field.number<<3|field.wire))...)
			out = append(out, field.bytes...)
		case 2:
			out = append(out, fieldBytes(field.number, field.bytes)...)
		}
	}
	return out
}

func readVarint(data []byte) (uint64, int) {
	var value uint64
	for i := 0; i < len(data) && i < 10; i++ {
		value |= uint64(data[i]&0x7f) << (7 * i)
		if data[i] < 0x80 {
			return value, i + 1
		}
	}
	return 0, 0
}

func concat(parts ...[]byte) []byte {
	var n int
	for _, part := range parts {
		n += len(part)
	}
	out := make([]byte, 0, n)
	for _, part := range parts {
		out = append(out, part...)
	}
	return out
}
