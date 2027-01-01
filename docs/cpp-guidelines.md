# C++ guidelines for Linda

Use these guidelines for new Linux code and for the [C++ migration](https://github.com/getlinda/linda/milestone/1). A failure inside a shared library can stop the user's screen reader. A failure in the keyboard helper can also leave the user unable to type. Design the failure path alongside the normal path.

## Fit the surrounding code

* Follow the target's language standard. Meson builds [virtual buffer storage](../meson.build) as C++20. Use tabs, braces on the opening line, `UpperCamelCase` types and `lowerCamelCase` functions and variables in new Linux code. Keep names used by existing C interfaces.
* Keep Linux adaptations in a wrapper where possible. Avoid reformatting imported NVDA code or mixing mechanical changes with behaviour changes.
* Use file-local helpers in an unnamed namespace. Include the headers you use. Document units, lifetime and threading assumptions where a caller needs them.

## Make ownership explicit

Prefer values and standard containers. Use `std::unique_ptr` for a single owner and a scoped wrapper with the correct release operation for file descriptors, subscriptions and library handles. A borrowed pointer, reference, `std::span` or `std::string_view` must stay within its owner's lifetime. Copy callback data before queuing it if the producer can reuse the storage.

Use shared ownership when an operation must finish after another thread removes a handle. [`lookupBuffer`](../engine/vbuf/vbufLinux.cpp) takes a reference while holding the registry lock. The caller releases that lock before locking the buffer. Removing the handle prevents new lookups while existing calls can still finish.

## Keep boundaries predictable

* Preserve the exported C names, parameter widths, calling conventions, ownership and error results that Python and other native callers expect. Keep C++ containers and exceptions inside the implementation. Catch exceptions at C entry points and callbacks, and translate failures to the documented result.
* Validate handles and check lengths before allocating, indexing or narrowing an integer. When reading a range, check the offset against the size first, then compare the length with the remaining size. An unchecked sum can wrap.
* Say whether offsets count bytes, code points or UTF-16 code units. The [buffer interface](../engine/vbuf/vbufLinux.cpp) counts UTF-16 units. A character outside the basic multilingual plane occupies two units. Exercise it across a selection or an update in a test.
* Treat messages from applications and devices as untrusted. Handle a malformed reply, a vanished object and a disconnected peer. Never log keystrokes, key names, codes or typed text, including on error paths.

## Keep speech and input responsive

* State which thread owns each object and how it stops. Cancel pending work and make sure callbacks can no longer use an object before destroying it. Use scoped locks and document the order if two locks are needed. Release locks before calling Python, invoking external callbacks or waiting for another thread.
* Bound work and waits on paths used by speech and input. Keep blocking I/O, allocation, logging and Python calls out of the PipeWire real-time callback. Test stopping speech while the audio service is unresponsive.
* Keep the keyboard helper's authorization, watchdog, emergency release and disconnect handling intact. Test failures in the [VM](../tests/linux/vm), where a failed grab cannot interfere with the developer's desktop.

## Review a port

Record the current behaviour before replacing it. Run the same case on both implementations and identify the binaries under test. Include a normal case, an error or cancellation case and shutdown with work outstanding. Use the [build and test guide](building.md#run-tests-in-the-development-shell) to recompile the native target and run desktop tests in the rig.

| Component | Starting points for comparison |
| --- | --- |
| PipeWire | [Audio sink tests](../tests/linux/test_pipewireSink.py) cover stop latency, gain and reconnection. |
| AT-SPI mirror and browse mode | Compare tree updates and navigation in [engine tests](../tests/linux/test_vbufEngine.py) and [browser tests](../tests/linux/test_browseUsable.py). |
| Virtual buffer storage | [Storage tests](../tests/linux/test_vbufStorage.py) cover the C interface and include a sanitizer build. |
| Keyboard helper | Check [protocol bytes](../tests/linux/test_keydProtocol.py), [input routing](../tests/linux/test_kernelKeys.py) and [Remote Access](../tests/linux/test_remoteAccess.py). |

Use AddressSanitizer and UndefinedBehaviorSanitizer for memory and arithmetic changes where supported. For shared-state changes, consider a separate ThreadSanitizer run. Report the checks that ran, the ones that could not run, and which desktop or hardware cases remain for [migration validation](https://github.com/getlinda/linda/issues/84).
