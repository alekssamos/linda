#pragma once

#include <stddef.h>
#include <stdint.h>

#ifdef __cplusplus
extern "C" {
#define BRE_NOEXCEPT noexcept
#else
#define BRE_NOEXCEPT
#endif
#define BRE_EXPORT __attribute__((visibility("default")))

// All input strings are borrowed UTF-8. Output streams contain length UTF-16
// code units. The caller owns each non-null output, including error strings,
// and must return it using the corresponding free function below.
// Render returns 1 for a stream and 0 for an error. Flag 1 enables progressive
// output and flag 2 enables reuse of unchanged children during later updates.
BRE_EXPORT int32_t bre_vbuf_render(const char* bus, const char* doc, int32_t handle, uint32_t flags,
	uint16_t** stream, size_t* length, char** info) BRE_NOEXCEPT;
// Next returns 1 for an update, 0 on timeout and -1 after shutdown or on error.
BRE_EXPORT int32_t bre_vbuf_next(
	uint32_t timeoutMs, uint16_t** stream, size_t* length, char** info) BRE_NOEXCEPT;
BRE_EXPORT void bre_vbuf_unwatch(const char* bus, const char* doc) BRE_NOEXCEPT;
BRE_EXPORT void bre_vbuf_reconcile(const char* bus, const char* doc) BRE_NOEXCEPT;
BRE_EXPORT void bre_vbuf_resync(const char* bus, const char* doc) BRE_NOEXCEPT;
BRE_EXPORT void bre_vbuf_shutdown(void) BRE_NOEXCEPT;
BRE_EXPORT void bre_vbuf_free_stream(uint16_t* stream, size_t length) BRE_NOEXCEPT;
BRE_EXPORT void bre_vbuf_free_str(char* s) BRE_NOEXCEPT;
BRE_EXPORT int32_t bre_vbuf_named_id(const char* path) BRE_NOEXCEPT;
BRE_EXPORT char* bre_vbuf_named_path(int32_t id) BRE_NOEXCEPT;

#undef BRE_NOEXCEPT
#undef BRE_EXPORT
#ifdef __cplusplus
}
#endif
