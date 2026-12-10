// smcscan - read Apple Silicon temperature keys straight from the SMC.
// Stats.app reads the same keys; it just never exposes them anywhere.
// Build: clang -O2 -o smcscan smcscan.c -framework IOKit -framework CoreFoundation
// Usage: ./smcscan            (JSON on stdout)
#include <CoreFoundation/CoreFoundation.h>
#include <IOKit/IOKitLib.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#define KERNEL_INDEX_SMC 2
#define SMC_CMD_READ_BYTES 5
#define SMC_CMD_READ_INDEX 8
#define SMC_CMD_READ_KEYINFO 9
#define SMC_CMD_READ_KEYINFO_COUNT 7

typedef struct {
    char major;
    char minor;
    char build;
    char reserved[1];
    uint16_t release;
} SMCKeyData_vers_t;

typedef struct {
    uint16_t version;
    uint16_t length;
    uint32_t cpuPLimit;
    uint32_t gpuPLimit;
    uint32_t memPLimit;
} SMCKeyData_pLimitData_t;

typedef struct {
    uint32_t dataSize;
    uint32_t dataType;
    uint8_t dataAttributes;
} SMCKeyData_keyInfo_t;

typedef struct {
    uint32_t key;
    SMCKeyData_vers_t vers;
    SMCKeyData_pLimitData_t pLimitData;
    SMCKeyData_keyInfo_t keyInfo;
    uint8_t result;
    uint8_t status;
    uint8_t data8;
    uint32_t data32;
    uint8_t bytes[32];
} SMCKeyData_t;

static io_connect_t conn;

static kern_return_t smc_call(int index, SMCKeyData_t *in, SMCKeyData_t *out) {
    size_t outSize = sizeof(SMCKeyData_t);
    size_t inSize = sizeof(SMCKeyData_t);
    return IOConnectCallStructMethod(conn, KERNEL_INDEX_SMC, in, inSize, out, &outSize);
}

static uint32_t fourcc(const char *s) {
    return ((uint32_t)(uint8_t)s[0] << 24) | ((uint32_t)(uint8_t)s[1] << 16) |
           ((uint32_t)(uint8_t)s[2] << 8) | (uint32_t)(uint8_t)s[3];
}

static void key_to_str(uint32_t k, char *out) {
    out[0] = (k >> 24) & 0xff;
    out[1] = (k >> 16) & 0xff;
    out[2] = (k >> 8) & 0xff;
    out[3] = k & 0xff;
    out[4] = 0;
}

static int smc_keyinfo(uint32_t key, SMCKeyData_keyInfo_t *info) {
    SMCKeyData_t in, out;
    memset(&in, 0, sizeof(in));
    memset(&out, 0, sizeof(out));
    in.key = key;
    in.data8 = SMC_CMD_READ_KEYINFO;
    if (smc_call(KERNEL_INDEX_SMC, &in, &out) != kIOReturnSuccess) return 0;
    if (out.result != 0) return 0;
    *info = out.keyInfo;
    return 1;
}

static int smc_read(uint32_t key, SMCKeyData_keyInfo_t *info, uint8_t *buf, size_t *len) {
    if (!smc_keyinfo(key, info)) return 0;
    SMCKeyData_t in, out;
    memset(&in, 0, sizeof(in));
    memset(&out, 0, sizeof(out));
    in.key = key;
    in.keyInfo = *info;
    in.data8 = SMC_CMD_READ_BYTES;
    if (smc_call(KERNEL_INDEX_SMC, &in, &out) != kIOReturnSuccess) return 0;
    if (out.result != 0) return 0;
    size_t n = info->dataSize > 32 ? 32 : info->dataSize;
    memcpy(buf, out.bytes, n);
    *len = n;
    return 1;
}

static int smc_index(uint32_t index, uint32_t *key) {
    SMCKeyData_t in, out;
    memset(&in, 0, sizeof(in));
    memset(&out, 0, sizeof(out));
    in.data8 = SMC_CMD_READ_INDEX;
    in.data32 = index;
    if (smc_call(KERNEL_INDEX_SMC, &in, &out) != kIOReturnSuccess) return 0;
    *key = out.key;
    return 1;
}

// sp78 = signed 7.8 fixed point (Intel-era temperature encoding);
// Apple Silicon exposes most temps as IEEE-754 "flt " — endianness is not documented,
// so try big-endian then little-endian and keep whichever lands in a plausible range.
static double decode(const SMCKeyData_keyInfo_t *info, const uint8_t *b, size_t len) {
    char t[5];
    key_to_str(info->dataType, t);
    if (strcmp(t, "sp78") == 0 && len >= 2) {
        int16_t raw = (int16_t)((b[0] << 8) | b[1]);
        return raw / 256.0;
    }
    if (strcmp(t, "flt ") == 0 && len >= 4) {
        float be, le;
        uint8_t rev[4] = {b[3], b[2], b[1], b[0]};
        memcpy(&be, b, 4);
        memcpy(&le, rev, 4);
        if (be > 0.5 && be <= 125.0) return (double)be;
        if (le > 0.5 && le <= 125.0) return (double)le;
        return -1;
    }
    return -1;
}

int main(int argc, char **argv) {
    io_service_t svc = IOServiceGetMatchingService(kIOMainPortDefault, IOServiceMatching("AppleSMC"));
    if (!svc) {
        fprintf(stderr, "AppleSMC not found\n");
        return 1;
    }
    if (IOServiceOpen(svc, mach_task_self(), 0, &conn) != kIOReturnSuccess) {
        fprintf(stderr, "IOServiceOpen failed (needs root?)\n");
        return 1;
    }

    SMCKeyData_keyInfo_t info;
    uint8_t buf[32];
    size_t len = 0;
    uint32_t count = 0;
    if (smc_read(fourcc("#KEY"), &info, buf, &len) && len >= 4) {
        count = ((uint32_t)buf[0] << 24) | ((uint32_t)buf[1] << 16) | ((uint32_t)buf[2] << 8) | buf[3];
    }
    if (!count) {
        fprintf(stderr, "cannot read #KEY\n");
        return 1;
    }

    printf("{");
    int first = 1;
    for (uint32_t i = 0; i < count; i++) {
        uint32_t key;
        if (!smc_index(i, &key)) continue;
        char name[5];
        key_to_str(key, name);
        if (name[0] != 'T') continue;
        double v;
        if (!smc_read(key, &info, buf, &len)) continue;
        v = decode(&info, buf, len);
        if (v <= 0.5 || v > 125.0) continue;
        char type[5];
        key_to_str(info.dataType, type);
        printf("%s\"%s\": {\"c\": %.1f, \"type\": \"%s\"}", first ? "" : ", ", name, v, type);
        first = 0;
    }
    printf("}\n");
    IOServiceClose(conn);
    IOObjectRelease(svc);
    return 0;
}
