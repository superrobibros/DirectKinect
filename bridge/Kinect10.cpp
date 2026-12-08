// DirectKinect - Virtual Kinect v1 (Kinect10.dll) Bridge for Windows x64
// Implements Microsoft Kinect for Windows SDK v1.x ABI (INuiSensor + INuiFrameTexture)
// backed by lock-free shared memory written by the DirectKinect host application.
// Wire-compatible with Local\LegacyWebcamKinectPose ("JDP1" v1) and
// Local\LegacyWebcamKinectImage ("JMI1" v1).

#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <oleauto.h>
#include <stdint.h>
#include <stdarg.h>
#include <stdio.h>
#include <string.h>
#include <math.h>
#include <new>

// -----------------------------------------------------------------------------
// Kinect for Windows SDK v1.8 ABI Types (x64)
// -----------------------------------------------------------------------------

#pragma pack(push, 8)

typedef struct _Vector4 {
    float x;
    float y;
    float z;
    float w;
} Vector4;

typedef enum _NUI_IMAGE_TYPE {
    NUI_IMAGE_TYPE_DEPTH_AND_PLAYER_INDEX = 0,
    NUI_IMAGE_TYPE_COLOR = 1,
    NUI_IMAGE_TYPE_COLOR_YUV = 2,
    NUI_IMAGE_TYPE_COLOR_RAW_YUV = 3,
    NUI_IMAGE_TYPE_DEPTH = 4,
    NUI_IMAGE_TYPE_COLOR_INFRARED = 5,
    NUI_IMAGE_TYPE_COLOR_RAW_BAYER = 6
} NUI_IMAGE_TYPE;

typedef enum _NUI_IMAGE_RESOLUTION {
    NUI_IMAGE_RESOLUTION_INVALID = -1,
    NUI_IMAGE_RESOLUTION_80x60 = 0,
    NUI_IMAGE_RESOLUTION_320x240 = 1,
    NUI_IMAGE_RESOLUTION_640x480 = 2,
    NUI_IMAGE_RESOLUTION_1280x960 = 3
} NUI_IMAGE_RESOLUTION;

typedef struct _NUI_LOCKED_RECT {
    INT   Pitch;
    INT   size;
    BYTE* pBits;
} NUI_LOCKED_RECT;

typedef struct _NUI_SURFACE_DESC {
    UINT Width;
    UINT Height;
} NUI_SURFACE_DESC;

typedef struct _NUI_IMAGE_VIEW_AREA {
    int  eDigitalZoom;
    LONG lCenterX;
    LONG lCenterY;
} NUI_IMAGE_VIEW_AREA;

struct INuiFrameTexture;

typedef struct _NUI_IMAGE_FRAME {
    LARGE_INTEGER        liTimeStamp;
    DWORD                dwFrameNumber;
    NUI_IMAGE_TYPE       eImageType;
    NUI_IMAGE_RESOLUTION eResolution;
    INuiFrameTexture*    pFrameTexture;
    DWORD                dwFrameFlags;
    NUI_IMAGE_VIEW_AREA  ViewArea;
} NUI_IMAGE_FRAME;

typedef enum _NUI_SKELETON_POSITION_TRACKING_STATE {
    NUI_SKELETON_POSITION_NOT_TRACKED = 0,
    NUI_SKELETON_POSITION_INFERRED    = 1,
    NUI_SKELETON_POSITION_TRACKED     = 2
} NUI_SKELETON_POSITION_TRACKING_STATE;

typedef enum _NUI_SKELETON_TRACKING_STATE {
    NUI_SKELETON_NOT_TRACKED    = 0,
    NUI_SKELETON_POSITION_ONLY  = 1,
    NUI_SKELETON_TRACKED        = 2
} NUI_SKELETON_TRACKING_STATE;

#define NUI_SKELETON_POSITION_COUNT 20
#define NUI_SKELETON_COUNT          6

typedef struct _NUI_SKELETON_DATA {
    NUI_SKELETON_TRACKING_STATE          eTrackingState;
    DWORD                                dwTrackingID;
    DWORD                                dwEnrollmentIndex;
    DWORD                                dwUserIndex;
    Vector4                              Position;
    Vector4                              SkeletonPositions[NUI_SKELETON_POSITION_COUNT];
    NUI_SKELETON_POSITION_TRACKING_STATE eSkeletonPositionTrackingState[NUI_SKELETON_POSITION_COUNT];
    DWORD                                dwQualityFlags;
} NUI_SKELETON_DATA;

typedef struct _NUI_SKELETON_FRAME {
    LARGE_INTEGER     liTimeStamp;
    DWORD             dwFrameNumber;
    DWORD             dwFlags;
    Vector4           vFloorClipPlane;
    Vector4           vNormalToGravity;
    NUI_SKELETON_DATA SkeletonData[NUI_SKELETON_COUNT];
} NUI_SKELETON_FRAME;

typedef struct _NUI_TRANSFORM_SMOOTH_PARAMETERS {
    FLOAT fSmoothing;
    FLOAT fCorrection;
    FLOAT fPrediction;
    FLOAT fJitterRadius;
    FLOAT fMaxDeviationRadius;
} NUI_TRANSFORM_SMOOTH_PARAMETERS;

#pragma pack(pop)

// Compile-time ABI checks against Kinect v1 x64 SDK struct sizes
static_assert(sizeof(NUI_SKELETON_FRAME) == 0xA68, "NUI_SKELETON_FRAME size mismatch");
static_assert(sizeof(NUI_IMAGE_FRAME) == 0x30, "NUI_IMAGE_FRAME size mismatch");

// -----------------------------------------------------------------------------
// Shared Memory Layouts (Seqlock Protected)
// -----------------------------------------------------------------------------

#define POSE_MAGIC  0x3150444AU // "JDP1"
#define IMAGE_MAGIC 0x31494D4AU // "JMI1"
#define SHM_VERSION 1U

#define COLOR_W 640
#define COLOR_H 480
#define MASK_W  320
#define MASK_H  240
#define COLOR_BYTES (COLOR_W * COLOR_H * 4)
#define MASK_BYTES  (MASK_W * MASK_H)

#pragma pack(push, 1)

struct SharedJoint {
    float x;
    float y;
    float z;
    float conf;
};

struct SharedPoseV1 {
    uint32_t    magic;
    uint32_t    version;
    uint32_t    seq;          // odd while writing, even when stable
    uint32_t    tracked;      // non-zero when a player is tracked
    uint64_t    timestamp_ms; // Unix epoch ms
    SharedJoint joints[NUI_SKELETON_POSITION_COUNT];
};

struct SharedImageV1 {
    uint32_t magic;
    uint32_t version;
    uint32_t seq;
    uint32_t valid;
    uint32_t width;
    uint32_t height;
    uint64_t timestamp_ms;
    uint8_t  bgra[COLOR_BYTES];
    uint8_t  mask[MASK_BYTES];
};

// Optional DirectKinect telemetry shared memory so the host UI can detect
// when the game has loaded and is actively polling frames.
#define TELEMETRY_MAGIC 0x31544B44U // "DKT1"
struct DirectKinectTelemetry {
    uint32_t magic;
    uint32_t version;
    uint32_t client_pid;
    uint32_t sensor_initialized;
    uint64_t last_skeleton_poll_ms;
    uint64_t last_color_poll_ms;
    uint64_t last_depth_poll_ms;
    uint64_t skeleton_frames_served;
    uint64_t image_frames_served;
};

#pragma pack(pop)

static_assert(sizeof(SharedPoseV1) == 0x158, "SharedPoseV1 size mismatch");
static_assert(sizeof(SharedImageV1) == 0x13EC20, "SharedImageV1 size mismatch");

// -----------------------------------------------------------------------------
// Helpers
// -----------------------------------------------------------------------------

static LARGE_INTEGER g_qpcFreq = {};
static LARGE_INTEGER g_qpcStart = {};
static LONG          g_initOnce = 0;
static LONG          g_autoLaunchAttempted = 0;

static uint64_t GetUnixTimeMs() {
    FILETIME ft;
    GetSystemTimeAsFileTime(&ft);
    ULARGE_INTEGER uli;
    uli.LowPart  = ft.dwLowDateTime;
    uli.HighPart = ft.dwHighDateTime;
    const uint64_t EPOCH_DIFF = 116444736000000000ULL;
    if (uli.QuadPart <= EPOCH_DIFF) return 0;
    return (uli.QuadPart - EPOCH_DIFF) / 10000ULL;
}

static LONGLONG GetRelativeTimeMs() {
    LARGE_INTEGER now;
    QueryPerformanceCounter(&now);
    if (g_qpcFreq.QuadPart <= 0) return 0;
    return ((now.QuadPart - g_qpcStart.QuadPart) * 1000LL) / g_qpcFreq.QuadPart;
}

static void LogMsg(const char* fmt, ...) {
    char buf[512];
    va_list args;
    va_start(args, fmt);
    int len = _vsnprintf_s(buf, sizeof(buf) - 3, _TRUNCATE, fmt, args);
    va_end(args);
    if (len < 0) len = (int)strlen(buf);
    buf[len++] = '\r';
    buf[len++] = '\n';
    buf[len] = '\0';

    HANDLE hFile = CreateFileA(
        "DirectKinect_Bridge.log",
        FILE_APPEND_DATA,
        FILE_SHARE_READ | FILE_SHARE_WRITE,
        nullptr,
        OPEN_ALWAYS,
        FILE_ATTRIBUTE_NORMAL,
        nullptr
    );
    if (hFile != INVALID_HANDLE_VALUE) {
        DWORD written = 0;
        WriteFile(hFile, buf, (DWORD)len, &written, nullptr);
        CloseHandle(hFile);
    }
}

static bool GetResolutionDims(NUI_IMAGE_RESOLUTION res, int* w, int* h) {
    switch (res) {
        case NUI_IMAGE_RESOLUTION_80x60:    *w = 80;   *h = 60;  return true;
        case NUI_IMAGE_RESOLUTION_320x240:  *w = 320;  *h = 240; return true;
        case NUI_IMAGE_RESOLUTION_640x480:  *w = 640;  *h = 480; return true;
        case NUI_IMAGE_RESOLUTION_1280x960: *w = 1280; *h = 960; return true;
        default: return false;
    }
}

// -----------------------------------------------------------------------------
// Telemetry Shared Memory Writer
// -----------------------------------------------------------------------------

static HANDLE                 g_telMap = nullptr;
static DirectKinectTelemetry* g_telView = nullptr;

static void EnsureTelemetry() {
    if (g_telView) return;
    g_telMap = CreateFileMappingW(
        INVALID_HANDLE_VALUE,
        nullptr,
        PAGE_READWRITE,
        0,
        sizeof(DirectKinectTelemetry),
        L"Local\\DirectKinectTelemetry"
    );
    if (g_telMap) {
        g_telView = (DirectKinectTelemetry*)MapViewOfFile(
            g_telMap, FILE_MAP_ALL_ACCESS, 0, 0, sizeof(DirectKinectTelemetry)
        );
        if (g_telView) {
            g_telView->magic = TELEMETRY_MAGIC;
            g_telView->version = 1;
            g_telView->client_pid = GetCurrentProcessId();
        }
    }
}

// -----------------------------------------------------------------------------
// Frame Texture COM Implementation
// -----------------------------------------------------------------------------

struct INuiFrameTexture : public IUnknown {
    virtual int     STDMETHODCALLTYPE BufferLen() = 0;
    virtual int     STDMETHODCALLTYPE Pitch() = 0;
    virtual HRESULT STDMETHODCALLTYPE LockRect(UINT Level, NUI_LOCKED_RECT* pLockedRect, RECT* pRect, DWORD Flags) = 0;
    virtual HRESULT STDMETHODCALLTYPE GetLevelDesc(UINT Level, NUI_SURFACE_DESC* pDesc) = 0;
    virtual HRESULT STDMETHODCALLTYPE UnlockRect(UINT Level) = 0;
};

class VirtualFrameTexture : public INuiFrameTexture {
public:
    volatile LONG refCount;
    BYTE*         buffer;
    int           bufferSize;
    int           pitch;
    int           width;
    int           height;

    VirtualFrameTexture()
        : refCount(1), buffer(nullptr), bufferSize(0), pitch(0), width(0), height(0) {}

    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID, void** ppv) override {
        if (!ppv) return E_POINTER;
        *ppv = this;
        AddRef();
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override {
        return (ULONG)InterlockedIncrement(&refCount);
    }
    ULONG STDMETHODCALLTYPE Release() override {
        LONG r = InterlockedDecrement(&refCount);
        if (r <= 0) {
            InterlockedExchange(&refCount, 1);
            return 1;
        }
        return (ULONG)r;
    }
    int STDMETHODCALLTYPE BufferLen() override { return bufferSize; }
    int STDMETHODCALLTYPE Pitch() override { return pitch; }
    HRESULT STDMETHODCALLTYPE LockRect(UINT, NUI_LOCKED_RECT* pLockedRect, RECT*, DWORD) override {
        if (!pLockedRect) return E_POINTER;
        pLockedRect->Pitch = pitch;
        pLockedRect->size  = bufferSize;
        pLockedRect->pBits = buffer;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE GetLevelDesc(UINT Level, NUI_SURFACE_DESC* pDesc) override {
        if (!pDesc) return E_POINTER;
        if (Level != 0) return E_INVALIDARG;
        pDesc->Width  = (UINT)width;
        pDesc->Height = (UINT)height;
        return S_OK;
    }
    HRESULT STDMETHODCALLTYPE UnlockRect(UINT) override {
        return S_OK;
    }
};

// -----------------------------------------------------------------------------
// Stream Slot & Shared Memory State
// -----------------------------------------------------------------------------

#define STREAM_MAGIC 0x5354524DU // "MRTS"
#define MAX_STREAMS  4

struct StreamSlot {
    uint32_t             magic;
    NUI_IMAGE_TYPE       type;
    NUI_IMAGE_RESOLUTION res;
    DWORD                flags;
    HANDLE               eventHandle;
    VirtualFrameTexture  texture;
    BYTE*                frameBuf;
    int                  frameBytes;
    int                  width;
    int                  height;
    int                  bpp;
    int                  pitch;
    volatile LONG        frameNumber;
};

static SRWLOCK  g_poseLock = SRWLOCK_INIT;
static HANDLE   g_poseMap = nullptr;
static const SharedPoseV1* g_poseView = nullptr;
static SharedJoint g_cachedJoints[NUI_SKELETON_POSITION_COUNT] = {};
static uint64_t g_lastLivePoseTick = 0;
static bool     g_hasCachedPose = false;
static int      g_lastPoseLogState = -1;
static volatile LONG g_skelFrameNum = 0;
static float    g_lastPlayerDepthMm = 2200.0f;

static SRWLOCK  g_imgLock = SRWLOCK_INIT;
static HANDLE   g_imgMap = nullptr;
static const SharedImageV1* g_imgView = nullptr;
static uint8_t* g_colorCopy = nullptr;
static uint8_t* g_maskCopy = nullptr;
static uint16_t* g_depthPlayerBuf = nullptr;
static uint16_t* g_depthOnlyBuf = nullptr;
static uint64_t g_lastImgCopyTick = 0;
static bool     g_hasImageFrame = false;

static bool ReadSharedPose(SharedPoseV1* out) {
    memset(out, 0, sizeof(*out));
    if (!g_poseView) {
        g_poseMap = OpenFileMappingW(FILE_MAP_READ, FALSE, L"Local\\LegacyWebcamKinectPose");
        if (!g_poseMap) return false;
        g_poseView = (const SharedPoseV1*)MapViewOfFile(g_poseMap, FILE_MAP_READ, 0, 0, sizeof(SharedPoseV1));
        if (!g_poseView) {
            CloseHandle(g_poseMap);
            g_poseMap = nullptr;
            return false;
        }
        if (g_poseView->magic != POSE_MAGIC || g_poseView->version != SHM_VERSION) {
            UnmapViewOfFile(g_poseView);
            CloseHandle(g_poseMap);
            g_poseView = nullptr;
            g_poseMap = nullptr;
            return false;
        }
    }

    for (int attempt = 0; attempt < 16; ++attempt) {
        uint32_t s1 = g_poseView->seq;
        if (s1 & 1U) {
            Sleep(attempt >= 4 ? 1 : 0);
            continue;
        }
        MemoryBarrier();
        memcpy(out, g_poseView, sizeof(SharedPoseV1));
        MemoryBarrier();
        uint32_t s2 = g_poseView->seq;
        if (s1 == s2 && (s2 & 1U) == 0 && out->magic == POSE_MAGIC && out->version == SHM_VERSION) {
            uint64_t now = GetUnixTimeMs();
            if (out->timestamp_ms == 0 || out->timestamp_ms > now + 5000ULL) {
                return false;
            }
            if (now > out->timestamp_ms && (now - out->timestamp_ms) > 2000ULL) {
                return false;
            }
            if (out->tracked == 0) {
                return false;
            }
            for (int i = 0; i < NUI_SKELETON_POSITION_COUNT; ++i) {
                const SharedJoint& j = out->joints[i];
                if (!isfinite(j.x) || !isfinite(j.y) || !isfinite(j.z) || !isfinite(j.conf)) return false;
                if (fabsf(j.x) > 100.0f || fabsf(j.y) > 100.0f || fabsf(j.z) > 100.0f) return false;
                if (j.conf < 0.0f || j.conf > 1.01f) return false;
            }
            return true;
        }
        Sleep(attempt >= 4 ? 1 : 0);
    }
    return false;
}

static void RefreshImageCaches() {
    uint64_t nowTick = GetTickCount64();

    AcquireSRWLockShared(&g_imgLock);
    bool freshEnough = g_hasImageFrame && (nowTick - g_lastImgCopyTick) < 8ULL;
    ReleaseSRWLockShared(&g_imgLock);
    if (freshEnough) return;

    AcquireSRWLockExclusive(&g_imgLock);
    if (!g_colorCopy)      g_colorCopy      = (uint8_t*)VirtualAlloc(nullptr, COLOR_BYTES, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!g_maskCopy)       g_maskCopy       = (uint8_t*)VirtualAlloc(nullptr, MASK_BYTES,  MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!g_depthPlayerBuf) g_depthPlayerBuf = (uint16_t*)VirtualAlloc(nullptr, MASK_BYTES * 2, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
    if (!g_depthOnlyBuf)   g_depthOnlyBuf   = (uint16_t*)VirtualAlloc(nullptr, MASK_BYTES * 2, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);

    if (!g_colorCopy || !g_maskCopy || !g_depthPlayerBuf || !g_depthOnlyBuf) {
        ReleaseSRWLockExclusive(&g_imgLock);
        return;
    }

    if (!g_imgView) {
        g_imgMap = OpenFileMappingW(FILE_MAP_READ, FALSE, L"Local\\LegacyWebcamKinectImage");
        if (g_imgMap) {
            g_imgView = (const SharedImageV1*)MapViewOfFile(g_imgMap, FILE_MAP_READ, 0, 0, sizeof(SharedImageV1));
            if (g_imgView) {
                if (g_imgView->magic != IMAGE_MAGIC || g_imgView->version != SHM_VERSION ||
                    g_imgView->width != COLOR_W || g_imgView->height != COLOR_H) {
                    UnmapViewOfFile(g_imgView);
                    CloseHandle(g_imgMap);
                    g_imgView = nullptr;
                    g_imgMap = nullptr;
                }
            } else {
                CloseHandle(g_imgMap);
                g_imgMap = nullptr;
            }
        }
    }

    bool liveImg = false;
    if (g_imgView) {
        for (int attempt = 0; attempt < 3; ++attempt) {
            uint32_t s1 = g_imgView->seq;
            if (s1 & 1U) {
                Sleep(0);
                continue;
            }
            MemoryBarrier();
            memcpy(g_colorCopy, g_imgView->bgra, COLOR_BYTES);
            memcpy(g_maskCopy,  g_imgView->mask, MASK_BYTES);
            uint32_t valid = g_imgView->valid;
            uint64_t ts    = g_imgView->timestamp_ms;
            uint32_t magic = g_imgView->magic;
            uint32_t ver   = g_imgView->version;
            MemoryBarrier();
            uint32_t s2 = g_imgView->seq;
            if (s1 == s2 && (s2 & 1U) == 0 && magic == IMAGE_MAGIC && ver == SHM_VERSION) {
                uint64_t nowMs = GetUnixTimeMs();
                bool tsOk = (ts != 0) && (ts <= nowMs + 5000ULL) &&
                            (nowMs <= ts || (nowMs - ts) <= 2000ULL);
                if (tsOk && valid != 0) {
                    liveImg = true;
                }
                break;
            }
            Sleep(0);
        }
    }

    if (!liveImg) {
        memset(g_colorCopy, 0, COLOR_BYTES);
        memset(g_maskCopy,  0, MASK_BYTES);
    }

    // Build 320x240 Kinect v1 16-bit depth frames:
    // Upper 13 bits = depth in millimeters, lower 3 bits = player index (1..6)
    float depthMm = g_lastPlayerDepthMm;
    if (depthMm < 800.0f)  depthMm = 800.0f;
    if (depthMm > 3800.0f) depthMm = 3800.0f;
    uint16_t fgDepthOnly   = (uint16_t)(((uint32_t)depthMm) << 3);
    uint16_t fgDepthPlayer = (uint16_t)(fgDepthOnly | 1U);
    uint16_t bgDepth       = (uint16_t)(4000U << 3); // 0x7D00

    for (int i = 0; i < MASK_BYTES; ++i) {
        if (liveImg && g_maskCopy[i] >= 0x40) {
            g_depthPlayerBuf[i] = fgDepthPlayer;
            g_depthOnlyBuf[i]   = fgDepthOnly;
        } else {
            g_depthPlayerBuf[i] = bgDepth;
            g_depthOnlyBuf[i]   = bgDepth;
        }
    }

    g_hasImageFrame   = true;
    g_lastImgCopyTick = nowTick;
    ReleaseSRWLockExclusive(&g_imgLock);
}

static void FillStreamBuffer(StreamSlot* slot) {
    if (!slot || !slot->frameBuf) return;
    RefreshImageCaches();

    AcquireSRWLockShared(&g_imgLock);
    if (!g_hasImageFrame) {
        memset(slot->frameBuf, 0, slot->frameBytes);
        ReleaseSRWLockShared(&g_imgLock);
        return;
    }

    if (slot->type == NUI_IMAGE_TYPE_COLOR) {
        if (slot->width == COLOR_W && slot->height == COLOR_H) {
            memcpy(slot->frameBuf, g_colorCopy, COLOR_BYTES);
        } else {
            uint32_t* dst = (uint32_t*)slot->frameBuf;
            const uint32_t* src = (const uint32_t*)g_colorCopy;
            for (int y = 0; y < slot->height; ++y) {
                int sy = (y * COLOR_H) / slot->height;
                for (int x = 0; x < slot->width; ++x) {
                    int sx = (x * COLOR_W) / slot->width;
                    dst[y * slot->width + x] = src[sy * COLOR_W + sx];
                }
            }
        }
    } else {
        const uint16_t* src = (slot->type == NUI_IMAGE_TYPE_DEPTH_AND_PLAYER_INDEX)
                                ? g_depthPlayerBuf : g_depthOnlyBuf;
        if (slot->width == MASK_W && slot->height == MASK_H) {
            memcpy(slot->frameBuf, src, MASK_BYTES * 2);
        } else {
            uint16_t* dst = (uint16_t*)slot->frameBuf;
            for (int y = 0; y < slot->height; ++y) {
                int sy = (y * MASK_H) / slot->height;
                for (int x = 0; x < slot->width; ++x) {
                    int sx = (x * MASK_W) / slot->width;
                    dst[y * slot->width + x] = src[sy * MASK_W + sx];
                }
            }
        }
    }

    ReleaseSRWLockShared(&g_imgLock);
}

// -----------------------------------------------------------------------------
// INuiSensor Interface Definition (Exact 34-slot Kinect v1.8 COM Vtable)
// -----------------------------------------------------------------------------

struct INuiAudioBeam;
struct INuiCoordinateMapper;
struct INuiColorCameraSettings;

struct INuiSensor : public IUnknown {
    virtual HRESULT STDMETHODCALLTYPE NuiInitialize(DWORD dwFlags) = 0;
    virtual void    STDMETHODCALLTYPE NuiShutdown() = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiSetFrameEndEvent(HANDLE hEvent, DWORD dwFrameEventFlag) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiImageStreamOpen(NUI_IMAGE_TYPE eImageType, NUI_IMAGE_RESOLUTION eResolution, DWORD dwImageFrameFlags, DWORD dwFrameLimit, HANDLE hNextFrameEvent, HANDLE* phStreamHandle) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiImageStreamSetImageFrameFlags(HANDLE hStream, DWORD dwImageFrameFlags) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiImageStreamGetImageFrameFlags(HANDLE hStream, DWORD* pdwImageFrameFlags) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiImageStreamGetNextFrame(HANDLE hStream, DWORD dwMillisecondsToWait, NUI_IMAGE_FRAME* pImageFrame) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiImageStreamReleaseFrame(HANDLE hStream, NUI_IMAGE_FRAME* pImageFrame) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiImageGetColorPixelCoordinatesFromDepthPixel(NUI_IMAGE_RESOLUTION eColorResolution, const NUI_IMAGE_VIEW_AREA* pcViewArea, LONG lDepthX, LONG lDepthY, USHORT usDepthValue, LONG* plColorX, LONG* plColorY) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiImageGetColorPixelCoordinatesFromDepthPixelAtResolution(NUI_IMAGE_RESOLUTION eColorResolution, NUI_IMAGE_RESOLUTION eDepthResolution, const NUI_IMAGE_VIEW_AREA* pcViewArea, LONG lDepthX, LONG lDepthY, USHORT usDepthValue, LONG* plColorX, LONG* plColorY) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiImageGetColorPixelCoordinateFrameFromDepthPixelFrameAtResolution(NUI_IMAGE_RESOLUTION eColorResolution, NUI_IMAGE_RESOLUTION eDepthResolution, DWORD cDepthValues, USHORT* pDepthValues, DWORD cColorCoordinates, LONG* pColorCoordinates) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiCameraElevationSetAngle(LONG lAngleDegrees) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiCameraElevationGetAngle(LONG* plAngleDegrees) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiSkeletonTrackingEnable(HANDLE hNextFrameEvent, DWORD dwFlags) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiSkeletonTrackingDisable() = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiSkeletonSetTrackedSkeletons(DWORD* TrackingIDs) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiSkeletonGetNextFrame(DWORD dwMillisecondsToWait, NUI_SKELETON_FRAME* pSkeletonFrame) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiTransformSmooth(NUI_SKELETON_FRAME* pSkeletonFrame, const NUI_TRANSFORM_SMOOTH_PARAMETERS* pSmoothingParams) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiGetAudioSource(INuiAudioBeam** ppDmo) = 0;
    virtual int     STDMETHODCALLTYPE NuiInstanceIndex() = 0;
    virtual BSTR    STDMETHODCALLTYPE NuiDeviceConnectionId() = 0;
    virtual BSTR    STDMETHODCALLTYPE NuiUniqueKinectId() = 0;
    virtual BSTR    STDMETHODCALLTYPE NuiAudioArrayId() = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiStatus() = 0;
    virtual DWORD   STDMETHODCALLTYPE NuiInitializationFlags() = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiGetCoordinateMapper(INuiCoordinateMapper** pMapping) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiImageFrameGetDepthImagePixelFrameTexture(HANDLE hStream, NUI_IMAGE_FRAME* pImageFrame, BOOL* pNearMode, INuiFrameTexture** ppTexture) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiGetColorCameraSettings(INuiColorCameraSettings** pCameraSettings) = 0;
    virtual BOOL    STDMETHODCALLTYPE NuiGetForceInfraredEmitterOff() = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiSetForceInfraredEmitterOff(BOOL fForceInfraredEmitterOff) = 0;
    virtual HRESULT STDMETHODCALLTYPE NuiAccelerometerGetCurrentReading(Vector4* pReading) = 0;
};

class DirectKinectSensor;
static DirectKinectSensor* g_sensor = nullptr;

class DirectKinectSensor : public INuiSensor {
public:
    volatile LONG refCount;
    DWORD         initFlags;
    HANDLE        skelEvent;
    HANDLE        frameEndEvent;
    StreamSlot    streams[MAX_STREAMS];
    volatile LONG pumperRunning;
    HANDLE        pumperThread;

    DirectKinectSensor()
        : refCount(1), initFlags(0), skelEvent(nullptr), frameEndEvent(nullptr),
          pumperRunning(0), pumperThread(nullptr) {
        memset(streams, 0, sizeof(streams));
    }

    static DWORD WINAPI EventPumperProc(LPVOID param) {
        DirectKinectSensor* self = (DirectKinectSensor*)param;
        while (InterlockedCompareExchange(&self->pumperRunning, 1, 1) == 1) {
            Sleep(33); // Authentic 30 Hz Kinect v1 hardware frame cadence (required by Just Dance move classifiers!)
            if (InterlockedCompareExchange(&self->pumperRunning, 1, 1) != 1) break;
            if (self->frameEndEvent) SetEvent(self->frameEndEvent);
            if (self->skelEvent)     SetEvent(self->skelEvent);
            for (int i = 0; i < MAX_STREAMS; ++i) {
                if (self->streams[i].magic == STREAM_MAGIC && self->streams[i].eventHandle) {
                    SetEvent(self->streams[i].eventHandle);
                }
            }
        }
        return 0;
    }

    void EnsurePumper() {
        if (InterlockedCompareExchange(&pumperRunning, 1, 0) == 0) {
            pumperThread = CreateThread(nullptr, 0, EventPumperProc, this, 0, nullptr);
            if (!pumperThread) {
                InterlockedExchange(&pumperRunning, 0);
            }
        }
    }

    StreamSlot* FindStream(HANDLE h) {
        for (int i = 0; i < MAX_STREAMS; ++i) {
            if ((HANDLE)&streams[i] == h && streams[i].magic == STREAM_MAGIC) {
                return &streams[i];
            }
        }
        return nullptr;
    }

    // IUnknown
    HRESULT STDMETHODCALLTYPE QueryInterface(REFIID, void** ppv) override {
        if (!ppv) return E_POINTER;
        *ppv = this;
        AddRef();
        return S_OK;
    }
    ULONG STDMETHODCALLTYPE AddRef() override {
        return (ULONG)InterlockedIncrement(&refCount);
    }
    ULONG STDMETHODCALLTYPE Release() override {
        LONG r = InterlockedDecrement(&refCount);
        if (r <= 0) {
            InterlockedExchange(&refCount, 1);
            return 1;
        }
        return (ULONG)r;
    }

    // INuiSensor
    HRESULT STDMETHODCALLTYPE NuiInitialize(DWORD dwFlags) override {
        initFlags = dwFlags;
        EnsureTelemetry();
        if (g_telView) g_telView->sensor_initialized = 1;
        LogMsg("[DirectKinect] NuiInitialize flags=0x%08lX", dwFlags);
        return S_OK;
    }

    void STDMETHODCALLTYPE NuiShutdown() override {
        LogMsg("[DirectKinect] NuiShutdown");
        InterlockedExchange(&pumperRunning, 0);
        if (pumperThread) {
            WaitForSingleObject(pumperThread, 500);
            CloseHandle(pumperThread);
            pumperThread = nullptr;
        }
        skelEvent = nullptr;
        frameEndEvent = nullptr;

        AcquireSRWLockExclusive(&g_poseLock);
        g_hasCachedPose = false;
        ReleaseSRWLockExclusive(&g_poseLock);

        for (int i = 0; i < MAX_STREAMS; ++i) {
            if (streams[i].frameBuf) {
                VirtualFree(streams[i].frameBuf, 0, MEM_RELEASE);
            }
            memset(&streams[i], 0, sizeof(StreamSlot));
        }
        initFlags = 0;
        if (g_telView) g_telView->sensor_initialized = 0;
    }

    HRESULT STDMETHODCALLTYPE NuiSetFrameEndEvent(HANDLE hEvent, DWORD dwFrameEventFlag) override {
        frameEndEvent = hEvent;
        if (hEvent) EnsurePumper();
        LogMsg("[DirectKinect] NuiSetFrameEndEvent event=%p flags=0x%08lX", hEvent, dwFrameEventFlag);
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE NuiImageStreamOpen(
        NUI_IMAGE_TYPE eImageType,
        NUI_IMAGE_RESOLUTION eResolution,
        DWORD dwImageFrameFlags,
        DWORD,
        HANDLE hNextFrameEvent,
        HANDLE* phStreamHandle
    ) override {
        if (!phStreamHandle) return E_POINTER;
        *phStreamHandle = nullptr;

        int w = 0, h = 0;
        if (!GetResolutionDims(eResolution, &w, &h)) return E_INVALIDARG;
        if (eImageType != NUI_IMAGE_TYPE_COLOR &&
            eImageType != NUI_IMAGE_TYPE_DEPTH &&
            eImageType != NUI_IMAGE_TYPE_DEPTH_AND_PLAYER_INDEX) {
            return E_INVALIDARG;
        }

        StreamSlot* slot = nullptr;
        for (int i = 0; i < MAX_STREAMS; ++i) {
            if (streams[i].magic != STREAM_MAGIC) {
                slot = &streams[i];
                break;
            }
        }
        if (!slot) return E_FAIL;

        memset(slot, 0, sizeof(StreamSlot));
        int bpp = (eImageType == NUI_IMAGE_TYPE_COLOR) ? 4 : 2;
        int pitch = w * bpp;
        int totalBytes = pitch * h;
        BYTE* buf = (BYTE*)VirtualAlloc(nullptr, totalBytes, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
        if (!buf) return E_OUTOFMEMORY;

        slot->magic       = STREAM_MAGIC;
        slot->type        = eImageType;
        slot->res         = eResolution;
        slot->flags       = dwImageFrameFlags;
        slot->eventHandle = hNextFrameEvent;
        slot->frameBuf    = buf;
        slot->frameBytes  = totalBytes;
        slot->width       = w;
        slot->height      = h;
        slot->bpp         = bpp;
        slot->pitch       = pitch;
        slot->frameNumber = 0;

        new (&slot->texture) VirtualFrameTexture();
        slot->texture.buffer     = buf;
        slot->texture.bufferSize = totalBytes;
        slot->texture.pitch      = pitch;
        slot->texture.width      = w;
        slot->texture.height     = h;

        FillStreamBuffer(slot);
        *phStreamHandle = (HANDLE)slot;

        EnsurePumper();
        if (hNextFrameEvent) SetEvent(hNextFrameEvent);

        LogMsg("[DirectKinect] NuiImageStreamOpen type=%d res=%d %dx%d bpp=%d handle=%p",
               (int)eImageType, (int)eResolution, w, h, bpp, (void*)slot);
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE NuiImageStreamSetImageFrameFlags(HANDLE hStream, DWORD dwImageFrameFlags) override {
        StreamSlot* slot = FindStream(hStream);
        if (!slot) return E_INVALIDARG;
        slot->flags = dwImageFrameFlags;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE NuiImageStreamGetImageFrameFlags(HANDLE hStream, DWORD* pdwImageFrameFlags) override {
        StreamSlot* slot = FindStream(hStream);
        if (!slot) return E_INVALIDARG;
        if (!pdwImageFrameFlags) return E_POINTER;
        *pdwImageFrameFlags = slot->flags;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE NuiImageStreamGetNextFrame(HANDLE hStream, DWORD, NUI_IMAGE_FRAME* pImageFrame) override {
        StreamSlot* slot = FindStream(hStream);
        if (!slot) return E_INVALIDARG;
        if (!pImageFrame) return E_POINTER;

        FillStreamBuffer(slot);

        memset(pImageFrame, 0, sizeof(NUI_IMAGE_FRAME));
        pImageFrame->liTimeStamp.QuadPart = GetRelativeTimeMs();
        pImageFrame->dwFrameNumber        = (DWORD)InterlockedIncrement(&slot->frameNumber);
        pImageFrame->eImageType           = slot->type;
        pImageFrame->eResolution          = slot->res;
        pImageFrame->pFrameTexture        = &slot->texture;
        pImageFrame->dwFrameFlags         = slot->flags;

        if (slot->eventHandle) ResetEvent(slot->eventHandle);

        EnsureTelemetry();
        if (g_telView) {
            uint64_t now = GetUnixTimeMs();
            if (slot->type == NUI_IMAGE_TYPE_COLOR) g_telView->last_color_poll_ms = now;
            else                                    g_telView->last_depth_poll_ms = now;
            g_telView->image_frames_served++;
        }
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE NuiImageStreamReleaseFrame(HANDLE hStream, NUI_IMAGE_FRAME*) override {
        StreamSlot* slot = FindStream(hStream);
        if (!slot) return E_INVALIDARG;
        if (slot->eventHandle) SetEvent(slot->eventHandle);
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE NuiImageGetColorPixelCoordinatesFromDepthPixel(
        NUI_IMAGE_RESOLUTION,
        const NUI_IMAGE_VIEW_AREA*,
        LONG lDepthX, LONG lDepthY, USHORT,
        LONG* plColorX, LONG* plColorY
    ) override {
        if (plColorX) *plColorX = lDepthX;
        if (plColorY) *plColorY = lDepthY;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE NuiImageGetColorPixelCoordinatesFromDepthPixelAtResolution(
        NUI_IMAGE_RESOLUTION eColorResolution,
        NUI_IMAGE_RESOLUTION eDepthResolution,
        const NUI_IMAGE_VIEW_AREA*,
        LONG lDepthX, LONG lDepthY, USHORT,
        LONG* plColorX, LONG* plColorY
    ) override {
        if (!plColorX || !plColorY) return E_POINTER;
        int cw = 0, ch = 0, dw = 0, dh = 0;
        if (!GetResolutionDims(eColorResolution, &cw, &ch) || !GetResolutionDims(eDepthResolution, &dw, &dh)) {
            return E_INVALIDARG;
        }
        *plColorX = (lDepthX * cw) / dw;
        *plColorY = (lDepthY * ch) / dh;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE NuiImageGetColorPixelCoordinateFrameFromDepthPixelFrameAtResolution(
        NUI_IMAGE_RESOLUTION eColorResolution,
        NUI_IMAGE_RESOLUTION eDepthResolution,
        DWORD cDepthValues, USHORT*,
        DWORD cColorCoordinates, LONG* pColorCoordinates
    ) override {
        if (!pColorCoordinates) return E_POINTER;
        int cw = 0, ch = 0, dw = 0, dh = 0;
        if (!GetResolutionDims(eColorResolution, &cw, &ch) || !GetResolutionDims(eDepthResolution, &dw, &dh)) {
            return E_INVALIDARG;
        }
        if ((cColorCoordinates / 2) < cDepthValues) return E_INVALIDARG;
        for (DWORD i = 0; i < cDepthValues; ++i) {
            int dy = (int)(i / (DWORD)dw);
            int dx = (int)(i % (DWORD)dw);
            pColorCoordinates[i * 2]     = (dx * cw) / dw;
            pColorCoordinates[i * 2 + 1] = (dy * ch) / dh;
        }
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE NuiCameraElevationSetAngle(LONG) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE NuiCameraElevationGetAngle(LONG* plAngleDegrees) override {
        if (!plAngleDegrees) return E_POINTER;
        *plAngleDegrees = 0;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE NuiSkeletonTrackingEnable(HANDLE hNextFrameEvent, DWORD dwFlags) override {
        LogMsg("[DirectKinect] NuiSkeletonTrackingEnable event=%p flags=0x%08lX", hNextFrameEvent, dwFlags);
        skelEvent = hNextFrameEvent;
        EnsurePumper();
        if (hNextFrameEvent) SetEvent(hNextFrameEvent);
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE NuiSkeletonTrackingDisable() override {
        if (skelEvent) ResetEvent(skelEvent);
        skelEvent = nullptr;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE NuiSkeletonSetTrackedSkeletons(DWORD* TrackingIDs) override {
        if (!TrackingIDs) return E_POINTER;
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE NuiSkeletonGetNextFrame(DWORD, NUI_SKELETON_FRAME* pSkeletonFrame) override {
        if (!pSkeletonFrame) return E_POINTER;

        memset(pSkeletonFrame, 0, sizeof(NUI_SKELETON_FRAME));
        pSkeletonFrame->liTimeStamp.QuadPart = GetRelativeTimeMs();
        pSkeletonFrame->dwFrameNumber        = (DWORD)InterlockedIncrement(&g_skelFrameNum);
        pSkeletonFrame->vFloorClipPlane      = { 0.0f,  1.0f, 0.0f, 0.0f };
        pSkeletonFrame->vNormalToGravity     = { 0.0f, -1.0f, 0.0f, 0.0f };

        AcquireSRWLockExclusive(&g_poseLock);
        SharedPoseV1 pose;
        bool live = ReadSharedPose(&pose);
        uint64_t nowTick = GetTickCount64();

        if ((int)live != g_lastPoseLogState) {
            g_lastPoseLogState = (int)live;
            LogMsg("[DirectKinect] Pose state -> %s", live ? "LIVE" : "NO_POSE");
        }

        bool emit = false;
        if (live) {
            memcpy(g_cachedJoints, pose.joints, sizeof(g_cachedJoints));
            g_lastLivePoseTick = nowTick;
            g_hasCachedPose = true;
            if (pose.joints[0].z > 0.4f && pose.joints[0].z < 4.0f) {
                g_lastPlayerDepthMm = pose.joints[0].z * 1000.0f;
            }
            emit = true;
        } else if (g_hasCachedPose && (nowTick - g_lastLivePoseTick) < 220ULL) {
            // Brief 220ms grace hold to avoid single-frame dropouts
            emit = true;
        } else {
            g_hasCachedPose = false;
        }

        if (emit) {
            NUI_SKELETON_DATA& sk = pSkeletonFrame->SkeletonData[0];
            sk.eTrackingState    = NUI_SKELETON_TRACKED;
            sk.dwTrackingID      = 1;
            sk.dwEnrollmentIndex = 0;
            sk.dwUserIndex       = 1;

            for (int i = 0; i < NUI_SKELETON_POSITION_COUNT; ++i) {
                const SharedJoint& j = g_cachedJoints[i];
                sk.SkeletonPositions[i] = { j.x, j.y, j.z, 1.0f };
                if (j.conf >= 0.45f)      sk.eSkeletonPositionTrackingState[i] = NUI_SKELETON_POSITION_TRACKED;
                else if (j.conf >= 0.20f) sk.eSkeletonPositionTrackingState[i] = NUI_SKELETON_POSITION_INFERRED;
                else                      sk.eSkeletonPositionTrackingState[i] = NUI_SKELETON_POSITION_NOT_TRACKED;
            }
            sk.Position = sk.SkeletonPositions[0]; // HIP_CENTER
        }
        ReleaseSRWLockExclusive(&g_poseLock);

        if (skelEvent) ResetEvent(skelEvent);

        EnsureTelemetry();
        if (g_telView) {
            g_telView->last_skeleton_poll_ms = GetUnixTimeMs();
            g_telView->skeleton_frames_served++;
        }
        return S_OK;
    }

    HRESULT STDMETHODCALLTYPE NuiTransformSmooth(NUI_SKELETON_FRAME* pSkeletonFrame, const NUI_TRANSFORM_SMOOTH_PARAMETERS*) override {
        return pSkeletonFrame ? S_OK : E_POINTER;
    }

    HRESULT STDMETHODCALLTYPE NuiGetAudioSource(INuiAudioBeam** ppDmo) override {
        if (ppDmo) *ppDmo = nullptr;
        return E_NOTIMPL;
    }

    int STDMETHODCALLTYPE NuiInstanceIndex() override { return 0; }
    BSTR STDMETHODCALLTYPE NuiDeviceConnectionId() override { return SysAllocString(L"DirectKinect-Virtual-Sensor"); }
    BSTR STDMETHODCALLTYPE NuiUniqueKinectId() override     { return SysAllocString(L"DirectKinect-Virtual-Sensor"); }
    BSTR STDMETHODCALLTYPE NuiAudioArrayId() override       { return SysAllocString(L"DirectKinect-Virtual-Sensor"); }
    HRESULT STDMETHODCALLTYPE NuiStatus() override          { return S_OK; }
    DWORD STDMETHODCALLTYPE NuiInitializationFlags() override { return initFlags; }

    HRESULT STDMETHODCALLTYPE NuiGetCoordinateMapper(INuiCoordinateMapper** pMapping) override {
        if (pMapping) *pMapping = nullptr;
        return E_NOTIMPL;
    }
    HRESULT STDMETHODCALLTYPE NuiImageFrameGetDepthImagePixelFrameTexture(HANDLE, NUI_IMAGE_FRAME*, BOOL* pNearMode, INuiFrameTexture** ppTexture) override {
        if (pNearMode) *pNearMode = FALSE;
        if (ppTexture) *ppTexture = nullptr;
        return E_NOTIMPL;
    }
    HRESULT STDMETHODCALLTYPE NuiGetColorCameraSettings(INuiColorCameraSettings** pCameraSettings) override {
        if (pCameraSettings) *pCameraSettings = nullptr;
        return E_NOTIMPL;
    }
    BOOL STDMETHODCALLTYPE NuiGetForceInfraredEmitterOff() override { return FALSE; }
    HRESULT STDMETHODCALLTYPE NuiSetForceInfraredEmitterOff(BOOL) override { return S_OK; }
    HRESULT STDMETHODCALLTYPE NuiAccelerometerGetCurrentReading(Vector4* pReading) override {
        if (!pReading) return E_POINTER;
        *pReading = { 0.0f, -1.0f, 0.0f, 0.0f };
        return S_OK;
    }
};

static DirectKinectSensor g_sensorStorage;

static void EnsureInitialized() {
    if (InterlockedCompareExchange(&g_initOnce, 1, 0) == 0) {
        QueryPerformanceFrequency(&g_qpcFreq);
        QueryPerformanceCounter(&g_qpcStart);
        g_sensor = &g_sensorStorage;
        EnsureTelemetry();
        LogMsg("[DirectKinect] Kinect10.dll x64 initialized");
    }
}

static bool WritePendingRelaunchFile(const wchar_t* path) {
    wchar_t exePath[MAX_PATH] = {};
    wchar_t cwdPath[MAX_PATH] = {};
    if (GetModuleFileNameW(nullptr, exePath, MAX_PATH) == 0) {
        return false;
    }
    GetCurrentDirectoryW(MAX_PATH, cwdPath);
    const wchar_t* cmdLine = GetCommandLineW();
    if (!cmdLine) cmdLine = L"";

    HANDLE hFile = CreateFileW(
        path,
        GENERIC_WRITE,
        0,
        nullptr,
        CREATE_ALWAYS,
        FILE_ATTRIBUTE_NORMAL,
        nullptr
    );
    if (hFile == INVALID_HANDLE_VALUE) {
        return false;
    }

    // Write UTF-16 LE BOM + simple key=value lines (exact cmdline preserved without INI quote stripping)
    const uint16_t bom = 0xFEFF;
    DWORD written = 0;
    WriteFile(hFile, &bom, sizeof(bom), &written, nullptr);

    wchar_t buf[4096] = {};
    int len = _snwprintf_s(
        buf,
        4096,
        _TRUNCATE,
        L"pid=%lu\r\nexe=%s\r\ncmdline=%s\r\ncwd=%s\r\n",
        (unsigned long)GetCurrentProcessId(),
        exePath,
        cmdLine,
        cwdPath
    );
    bool ok = (len > 0) && WriteFile(hFile, buf, (DWORD)(len * sizeof(wchar_t)), &written, nullptr);
    CloseHandle(hFile);
    return ok;
}

static void TryAutoLaunchHost() {
    if (InterlockedCompareExchange(&g_autoLaunchAttempted, 1, 0) != 0) {
        return;
    }

    // Prevent any relaunch loop when this game instance was already launched by DirectKinect
    wchar_t relaunchFlag[16] = {};
    if (GetEnvironmentVariableW(L"DIRECTKINECT_RELAUNCHED", relaunchFlag, 16) > 0) {
        return;
    }

    // If DirectKinect is already running, do nothing
    HANDLE hMtx = OpenMutexW(SYNCHRONIZE, FALSE, L"Local\\DirectKinectAppRunning");
    if (hMtx) {
        CloseHandle(hMtx);
        return;
    }

    wchar_t localAppData[MAX_PATH] = {};
    DWORD n = GetEnvironmentVariableW(L"LOCALAPPDATA", localAppData, MAX_PATH);
    if (n == 0 || n >= MAX_PATH - 48) {
        return;
    }

    wchar_t iniPath[MAX_PATH] = {};
    _snwprintf_s(iniPath, MAX_PATH, _TRUNCATE, L"%s\\DirectKinect\\autolaunch.ini", localAppData);

    UINT enabled = GetPrivateProfileIntW(L"DirectKinect", L"enabled", 0, iniPath);
    if (enabled == 0) {
        return;
    }

    wchar_t exeBuf[MAX_PATH] = {};
    wchar_t scriptBuf[MAX_PATH] = {};
    wchar_t cwdBuf[MAX_PATH] = {};
    GetPrivateProfileStringW(L"DirectKinect", L"exe", L"", exeBuf, MAX_PATH, iniPath);
    GetPrivateProfileStringW(L"DirectKinect", L"script", L"", scriptBuf, MAX_PATH, iniPath);
    GetPrivateProfileStringW(L"DirectKinect", L"cwd", L"", cwdBuf, MAX_PATH, iniPath);
    if (exeBuf[0] == L'\0') {
        return;
    }

    wchar_t pendingPath[MAX_PATH] = {};
    _snwprintf_s(pendingPath, MAX_PATH, _TRUNCATE, L"%s\\DirectKinect\\pending_relaunch.txt", localAppData);
    bool wrotePending = WritePendingRelaunchFile(pendingPath);

    wchar_t cmdBuf[1024] = {};
    if (scriptBuf[0] != L'\0') {
        _snwprintf_s(
            cmdBuf,
            1024,
            _TRUNCATE,
            wrotePending ? L"\"%s\" \"%s\" --relaunch-game" : L"\"%s\" \"%s\"",
            exeBuf,
            scriptBuf
        );
    } else {
        _snwprintf_s(
            cmdBuf,
            1024,
            _TRUNCATE,
            wrotePending ? L"\"%s\" --relaunch-game" : L"\"%s\"",
            exeBuf
        );
    }

    STARTUPINFOW si = {};
    si.cb = sizeof(si);
    PROCESS_INFORMATION pi = {};
    const wchar_t* cwdPtr = (cwdBuf[0] != L'\0') ? cwdBuf : nullptr;

    BOOL ok = CreateProcessW(
        exeBuf,
        cmdBuf,
        nullptr,
        nullptr,
        FALSE,
        DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP,
        nullptr,
        cwdPtr,
        &si,
        &pi
    );
    if (ok) {
        CloseHandle(pi.hThread);
        CloseHandle(pi.hProcess);
        if (wrotePending) {
            // Exit this early game instance immediately so it releases the PC webcam;
            // DirectKinect will fully initialize (claiming the camera & loading the pose model)
            // and then relaunch the game with DIRECTKINECT_RELAUNCHED=1!
            LogMsg("[DirectKinect] Handed off to DirectKinect (pid=%lu); exiting to release camera first",
                   (unsigned long)GetCurrentProcessId());
            ExitProcess(0);
        }
        LogMsg("[DirectKinect] Auto-launched DirectKinect host app");
    } else {
        if (wrotePending) {
            DeleteFileW(pendingPath);
        }
        LogMsg("[DirectKinect] Auto-launch failed (err=%lu)", GetLastError());
    }
}

// -----------------------------------------------------------------------------
// Exported Kinect v1 C API
// -----------------------------------------------------------------------------

extern "C" {

HRESULT WINAPI NuiGetSensorCount(int* pCount) {
    EnsureInitialized();
    TryAutoLaunchHost();
    if (!pCount) return E_POINTER;
    *pCount = 1;
    return S_OK;
}

HRESULT WINAPI NuiCreateSensorByIndex(int index, INuiSensor** ppNuiSensor) {
    EnsureInitialized();
    TryAutoLaunchHost();
    if (!ppNuiSensor) return E_POINTER;
    if (index != 0) {
        *ppNuiSensor = nullptr;
        return E_INVALIDARG;
    }
    g_sensor->AddRef();
    *ppNuiSensor = g_sensor;
    LogMsg("[DirectKinect] NuiCreateSensorByIndex(0)");
    return S_OK;
}

HRESULT WINAPI NuiCreateSensorById(const OLECHAR*, INuiSensor** ppNuiSensor) {
    EnsureInitialized();
    TryAutoLaunchHost();
    if (!ppNuiSensor) return E_POINTER;
    g_sensor->AddRef();
    *ppNuiSensor = g_sensor;
    LogMsg("[DirectKinect] NuiCreateSensorById");
    return S_OK;
}

void WINAPI NuiSetDeviceStatusCallback(void*, void*) {
    // Virtual sensor is always connected
}

void WINAPI NuiShutdown() {
    EnsureInitialized();
    if (g_sensor) g_sensor->NuiShutdown();
}

HRESULT WINAPI NuiSkeletonGetNextFrame(DWORD dwMillisecondsToWait, NUI_SKELETON_FRAME* pSkeletonFrame) {
    EnsureInitialized();
    return g_sensor->NuiSkeletonGetNextFrame(dwMillisecondsToWait, pSkeletonFrame);
}

HRESULT WINAPI NuiSkeletonSetTrackedSkeletons(DWORD* TrackingIDs) {
    EnsureInitialized();
    return g_sensor->NuiSkeletonSetTrackedSkeletons(TrackingIDs);
}

HRESULT WINAPI NuiImageGetColorPixelCoordinatesFromDepthPixel(
    NUI_IMAGE_RESOLUTION eColorResolution,
    const NUI_IMAGE_VIEW_AREA* pcViewArea,
    LONG lDepthX, LONG lDepthY, USHORT usDepthValue,
    LONG* plColorX, LONG* plColorY
) {
    EnsureInitialized();
    return g_sensor->NuiImageGetColorPixelCoordinatesFromDepthPixel(
        eColorResolution, pcViewArea, lDepthX, lDepthY, usDepthValue, plColorX, plColorY
    );
}

BOOL WINAPI DllMain(HINSTANCE, DWORD reason, LPVOID) {
    if (reason == DLL_PROCESS_ATTACH) {
        EnsureInitialized();
    }
    return TRUE;
}

} // extern "C"
