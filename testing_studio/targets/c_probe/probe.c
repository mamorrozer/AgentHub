/* SNAP-1 C probe: independent frame encoder/decoder used by the external-tool
 * adapter.  Standard C99, no dependencies, no network, no hardware.
 *
 *   probe.exe --selftest
 *   probe.exe --decode "A5 5A 01 ..."
 */
#include <stdio.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

#define SYNC 0xA55A
#define MAX_PAYLOAD 256

static uint16_t crc16_ccitt_false(const uint8_t *data, size_t len) {
    uint16_t crc = 0xFFFF;
    size_t i;
    int bit;
    for (i = 0; i < len; i++) {
        crc ^= (uint16_t)(data[i] << 8);
        for (bit = 0; bit < 8; bit++) {
            if (crc & 0x8000) crc = (uint16_t)((crc << 1) ^ 0x1021);
            else crc = (uint16_t)(crc << 1);
        }
    }
    return crc;
}

static void put_u16be(uint8_t *p, uint16_t v) { p[0] = (uint8_t)(v >> 8); p[1] = (uint8_t)v; }
static uint16_t get_u16be(const uint8_t *p) { return (uint16_t)((p[0] << 8) | p[1]); }

static size_t build_frame(uint8_t msg_type, uint16_t seq, const uint8_t *payload,
                          uint16_t payload_len, uint8_t *out) {
    size_t body_len = 6 + payload_len;
    out[0] = (uint8_t)(SYNC >> 8); out[1] = (uint8_t)SYNC;
    out[2] = 1; out[3] = msg_type;
    put_u16be(out + 4, seq);
    put_u16be(out + 6, payload_len);
    if (payload_len) memcpy(out + 8, payload, payload_len);
    put_u16be(out + 8 + payload_len, crc16_ccitt_false(out + 2, body_len));
    return (size_t)(10 + payload_len);
}

static void print_hex(const uint8_t *data, size_t len) {
    size_t i;
    for (i = 0; i < len; i++) printf("%02X%s", data[i], i + 1 == len ? "" : " ");
}

static int decode_hex(const char *text, uint8_t *out, size_t cap, size_t *out_len) {
    size_t n = 0;
    const char *p = text;
    while (*p && n < cap) {
        while (*p == ' ' || *p == '\t' || *p == '\n' || *p == '\r') p++;
        if (!*p) break;
        {
            char pair[3] = {0, 0, 0};
            if (!p[0] || !p[1]) return -1;
            pair[0] = p[0]; pair[1] = p[1];
            out[n++] = (uint8_t)strtoul(pair, NULL, 16);
            p += 2;
        }
    }
    *out_len = n;
    return 0;
}

int main(int argc, char **argv) {
    uint8_t frame[512];
    size_t len = 0;
    if (argc >= 2 && strcmp(argv[1], "--selftest") == 0) {
        uint8_t payload[4];
        uint16_t id = 0x1234;
        uint16_t crc;
        payload[0] = 0; payload[1] = 0;
        payload[2] = (uint8_t)(id >> 8); payload[3] = (uint8_t)id;
        len = build_frame(1, 1, payload, 4, frame);
        crc = get_u16be(frame + 8 + 4);
        printf("{\"ok\":true,\"tool\":\"snap1-c-probe\",\"msg_type\":1,\"seq\":1,"
               "\"payload_len\":4,\"crc\":\"0x%04X\",\"frame_len\":%u,\"frame\":\"",
               crc, (unsigned)len);
        print_hex(frame, len);
        printf("\"}\n");
        return 0;
    }
    if (argc >= 3 && strcmp(argv[1], "--decode") == 0) {
        uint16_t declared, crc_calc, crc_got;
        if (decode_hex(argv[2], frame, sizeof(frame), &len) != 0 || len < 10) {
            printf("{\"ok\":false,\"error\":\"bad hex or short frame\"}\n");
            return 2;
        }
        if (get_u16be(frame) != SYNC) {
            printf("{\"ok\":false,\"error\":\"bad sync\"}\n");
            return 3;
        }
        declared = get_u16be(frame + 6);
        if ((size_t)declared + 10 != len) {
            printf("{\"ok\":false,\"error\":\"length mismatch\",\"declared\":%u,"
                   "\"actual\":%u}\n", declared, (unsigned)len);
            return 4;
        }
        crc_calc = crc16_ccitt_false(frame + 2, (size_t)declared + 6);
        crc_got = get_u16be(frame + 8 + declared);
        printf("{\"ok\":%s,\"msg_type\":%u,\"seq\":%u,\"payload_len\":%u,"
               "\"crc_got\":\"0x%04X\",\"crc_calc\":\"0x%04X\"}\n",
               crc_got == crc_calc ? "true" : "false", frame[3],
               get_u16be(frame + 4), declared, crc_got, crc_calc);
        return crc_got == crc_calc ? 0 : 5;
    }
    fprintf(stderr, "usage: probe --selftest | --decode <HEX>\n");
    return 1;
}
