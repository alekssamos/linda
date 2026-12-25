#pragma once
#include <chrono>
#include <cstdint>
#include <optional>
#include <span>
#include <string>
#include <string_view>
#include <vector>

namespace keyd {
using namespace std::chrono_literals;
using Clock = std::chrono::steady_clock;
using Time = Clock::time_point;
using Duration = Clock::duration;

//! The protocol between linda-keyd and the one client it serves, Linda's kernel key source. This
//! module is the whole of it: a client can be written from what is here without reading the rest
//! of the helper.
//!
//! # The socket
//!
//! The helper listens on [`SOCKET_PATH`], a Unix socket of type `SOCK_SEQPACKET`. Each message is
//! one packet: the kernel keeps the boundaries, so there is no length prefix, and a message is
//! never split or run together with another. In Python that is
//! `socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET)`, `connect`, `send` of one message and
//! `recv(256)` of one message.
//!
//! The first byte of a message is its type. The client's types are below 0x80, the helper's 0x80
//! and above. Integers are little-endian and fields are packed with no padding: the Python
//! `struct` format given with each message is its exact layout, and a message whose length is not
//! that format's size is malformed. A message that ends in text has its fixed part first and UTF-8
//! text in the rest of the packet. No empty packet is ever sent, so reading zero bytes means that
//! the other side has closed the connection.
//!
//! # The conversation
//!
//! 1. The client connects and sends HELLO within [`HELLO_TIMEOUT`].
//! 2. The helper checks who is calling: the peer's credentials on the socket, then logind, which
//!    must place the process in the session that is in front on seat0 (or, for a process outside
//!    any session, the user's graphical session, which must be that one), then polkit, which must
//!    allow the process the action [`POLKIT_ACTION`]. It answers WELCOME, or GOODBYE and closes.
//!    Only one client is admitted at a time: another of the session in front is turned away with
//!    GOODBYE BUSY, and one of a session that is not in front gives way to a newcomer of the
//!    session that is, with GOODBYE REPLACED.
//! 3. From WELCOME on, the client sends something at least every [`HEARTBEAT_INTERVAL`], a
//!    HEARTBEAT when it has nothing else to say. The helper answers each HEARTBEAT with a HEARTBEAT
//!    carrying the same counter, which lets the client see that the helper is alive too. After
//!    [`HEARTBEAT_TIMEOUT`] of silence the helper lets go of everything and sends GOODBYE SILENT.
//! 4. START asks the helper to capture. The first time, it makes its virtual keyboard and waits
//!    for the desktop to take it up, which takes about a second. It then opens every keyboard of
//!    the seat and grabs each one as soon as none of its keys is down, telling the client about
//!    each with DEVICE. LOCKS says which lock lights are on as soon as the helper knows, and again
//!    whenever they change.
//! 5. While a keyboard is held, every press, release and repeat read from it comes to the client
//!    as KEY, in the order read, at once. A press asks for a verdict: the client answers VERDICT,
//!    keep or pass. A release and a repeat ask nothing: a key whose press was kept has its repeats
//!    and its release kept, and one whose press was passed has them passed. The helper puts a press
//!    on its virtual keyboard only once every press read before it has been decided, so the client
//!    may be sent several presses before it has answered the first, and answers them in any order.
//!    A release waits behind the presses read before it, in the same way, if its key is one of the
//!    modifiers (both Shifts, Controls, Alts and Supers, and Caps Lock), or if its own press, or an
//!    earlier press of the same key, is still waiting ahead of it; any other release goes out as
//!    soon as its press has gone out, ahead of presses still waiting, so that a key let go of is
//!    not held down long enough for the desktop to repeat it. A release overtaking another key's press changes
//!    nothing for a program.
//!    A press not answered within [`VERDICT_TIMEOUT`] of its reading is passed on, and EXPIRED
//!    says so, once every press read before it has been decided: at its bound, or later, when a
//!    press before it holds the line longer (with WAIT). After a freeze of the whole helper that it
//!    forgives, as across a suspend, the bound of every press still waiting runs afresh from the
//!    thaw, the client having been frozen too, so EXPIRED may come well after the press's reading
//!    plus its bound by the client's clock. Until EXPIRED, a verdict for it counts, after its
//!    bound too; one that comes after EXPIRED is ignored. When the client fails to answer a run
//!    of presses spanning [`UNANSWERED_SPAN`], the helper lets go and sends GOODBYE UNANSWERED;
//!    what makes a run is given with that bound.
//! 6. STOP asks the helper to let go, which it confirms with RELEASED STOPPED.
//! 7. RELEASED, for whatever reason, means the helper holds no keyboard any more and has released
//!    every key it held down on its virtual keyboard; the client should take every key it was told
//!    is down as up. After BACKGROUND and SESSION_UNKNOWN the helper captures again by itself once
//!    the client's session is in front again; after any other reason only a new START does.
//! 8. GOODBYE comes before the helper closes the connection, with the reason. Whenever the
//!    connection ends, for any reason, the helper has let go of everything.
//!
//! Whenever the helper lets go, with RELEASED or as the connection ends, the presses still waiting
//! for a verdict are passed on as if their bounds had come, each put on the virtual keyboard and
//! released again with the rest, so that the application has had them; a verdict that comes for
//! one later is ignored. Only after the emergency chord are those dropped instead: neither the
//! virtual keyboard nor the application has them. Keys read and not yet dealt with when the
//! helper lets go (the rest of what it read with the chord's last key), and what each keyboard has
//! for it as it is let go of, go on to the application as taps, pressed and released at once,
//! whatever the reason for letting go, the emergency chord included. They come too late for the
//! client to be asked, and each is sent as a KEY press and a KEY release without flags, in the
//! order they go out; a key the client was told is down whose release is read there is sent its
//! release, without flags, as it is read, so before any later press of it. All of this comes
//! before the RELEASED that follows: on STOP, on the emergency chord, and on
//! BACKGROUND for a sleep. A tap the virtual keyboard did not take is not sent, so on
//! VIRTUAL_KEYBOARD none is, since none goes out. A client the helper drops, whose connection has
//! ended, or whose session is not in front, as on BACKGROUND for another session and on
//! SESSION_UNKNOWN, is sent none: what went to another session is none of its business.
//!
//! After the kernel has dropped events for a keyboard, the helper deals with nothing more of what
//! it read with the loss, asks the kernel which keys are down, and compares the answer with the
//! keys on that keyboard it has told the client are down, by a press not yet followed by its
//! release. It sends, before any KEY for an event read after the answer:
//!
//! - for each key told down that the kernel has up, in rising order of code, a release flagged
//!   [`KEY_SYNTHETIC`] alone;
//! - then for each key the kernel has down that was not told down and that modifies others, one
//!   of [`MODIFIERS`] or
//!   [`READER_MODIFIERS`], in rising order of code, a press flagged
//!   [`KEY_ASK`] and [`KEY_SYNTHETIC`]; the numpad's Insert only while the Num Lock light is off,
//!   since with it on the key is 0. Rising order of code is not the order the keys went down,
//!   which cannot be known. Such a press wants a verdict, which [`VERDICT_TIMEOUT`], WAIT,
//!   EXPIRED and the run of unanswered presses govern as for any press, and a press read after it
//!   waits for it in line as behind any press. It went down at a moment that cannot be known,
//!   perhaps before keys now taken as down; every key read after it was typed under it, for as
//!   long as its release has not come. Its release comes as for any key: without flags once read,
//!   or flagged [`KEY_SYNTHETIC`] alone if it is lost to a further loss of events or its keyboard
//!   vanishes. Let go of after the answer, it is a press and a release with nothing between. What
//!   reaches the virtual keyboard depends on the key:
//!   - one of the [`MODIFIERS`] but Caps Lock, passed, is held back from
//!     the virtual keyboard until a press goes out there, and goes there just before that press;
//!     several held back go together, in the order told. Let go of before then, it never goes
//!     there at all, nor its release, so that a modifier whose combination was lost with the
//!     loss, Alt of Alt+F4, does not reach the program alone. Until then the client has it down
//!     and the virtual keyboard has not; as the helper lets go it is simply dropped;
//!   - Caps Lock, passed, goes on the virtual keyboard at once, as any press: its press is what
//!     toggles the lock, as when it is typed by hand, and the light follows from the desktop;
//!   - Insert and the numpad's Insert, modifiers to the screen reader alone and keys like any
//!     other to a program, never go on the virtual keyboard, nor their release: the verdict on
//!     such a press is taken, and changes nothing there, since typed late it would come under
//!     whatever modifiers the answer found with it, Shift+Insert for Insert pressed first;
//! - and nothing for any other key the kernel has down that was not told down: neither its
//!   repeats nor its release are sent, and a later press of it is sent as any press.
//!
//! The answer can count a press the helper reads only after it, since the kernel sets a key's bit
//! as the driver reports it and hands the event to readers only at the end of the packet. Such a
//! press is sent as an ordinary press, unless a made-up press of that key was just sent, in which
//! case nothing more is. A key typed during the loss is lost, and so is one held across it that
//! does not modify others, until it is pressed again.
//!
//! The emergency chord, Backspace, Escape and Enter (the main one or the numpad's) held down
//! together on the keyboards the helper holds, is read by the helper itself before it does anything else with a key. It lets go of
//! every keyboard, drops the keys still waiting for a verdict, and sends RELEASED EMERGENCY. It
//! works however the client is behaving, and the helper captures again only on a new START. The
//! user pressed it because something was wrong, so a client must not send that START by itself:
//! only when the user asks for kernel capture again, or once the client has been restarted.
//!
//! # Versions and what comes later
//!
//! HELLO names the one protocol version the client speaks. The helper serves only
//! [`PROTOCOL_VERSION`] and turns any other away with GOODBYE VERSION, which carries the version it
//! does speak, so that a client that knows several can connect again with that one. A version's
//! messages never change; a change that would break a client gets a new version, which a helper
//! may serve beside the old one.
//!
//! Additions within a version come as features. HELLO asks for a set of feature bits and WELCOME
//! grants those the helper knows. The helper sends a message type that a feature brings only to a
//! client it granted that feature, and a client sends one only once the feature is granted; any
//! other type is malformed, and the helper ends the connection over it. A client should still
//! ignore a helper message of a type it does not know.
//!
//! Version 1's first feature is [`FEATURE_WAIT`]. With it granted, the client may answer a press
//! still waiting for its verdict with VERDICT [`VERDICT_WAIT`], which holds it for longer: the
//! press's bound becomes [`VERDICT_WAIT_TIMEOUT`] from its reading instead of [`VERDICT_TIMEOUT`],
//! for when the client cannot yet tell whether it wants the key, as when its reader has not yet
//! followed the focus. Everything else about the press is as before:
//! - Only the first WAIT for a press counts. A WAIT for a press that is not waiting (answered,
//!   passed on at its bound, or let go of) changes nothing, as a late VERDICT does not.
//! - The press is still answered with keep or pass, at any time before its longer bound; without
//!   an answer by then it is passed on and EXPIRED is sent, as at the usual bound.
//! - The order rule of point 5 holds: presses read after it wait behind it, each with its own bound
//!   from its own reading, and each may itself be answered, WAIT included, while it waits; releases
//!   wait behind it or go ahead of it as point 5 says.
//! - WAIT is no answer to the rule of UNANSWERED_SPAN: a press passed on at its bound after a WAIT
//!   counts as unanswered, so a client that answers only WAIT is dropped by it as one that says
//!   nothing is, when it holds up typing for UNANSWERED_SPAN.
//! - The emergency chord is read as each key comes, before it goes in line, so no press held by
//!   WAIT delays it.
//! - Heartbeats and every other bound are as before.
//!
//! A client that sends VERDICT 2 without FEATURE_WAIT granted is dropped as for any malformed
//! message. A helper without the feature grants it not, and the client answers within
//! VERDICT_TIMEOUT as it would anyway.
//!
//! # Typing, the late pass and the virtual keyboard seen
//!
//! Three more features of version 1 are specified here, [`FEATURE_TYPING`], [`FEATURE_LATE_PASS`]
//! and [`FEATURE_VIRTUAL_SEEN`], and this helper grants them all. Until WELCOME grants a feature its
//! messages are malformed, as for any other: the helper ends the connection of a client that sends
//! TYPE without FEATURE_TYPING granted, or LATE_PASS without FEATURE_LATE_PASS, and sends no VIRTUAL
//! to a client not granted the light probe, nor TYPED to a client not granted typing. A client
//! written from this text asks for what it wants, and sends a feature's messages only once WELCOME
//! has granted it.
//!
//! ## Typing, with FEATURE_TYPING
//!
//! For keys the client sends rather than reads: Remote Access, and the screen reader's own sent
//! keys, in a session where it has no other way to type. TYPE: a tag of the client's choosing, the
//! evdev key code, the value, 1 to press or 0 to release, and the mode:
//! - [`TYPE_DECIDE`]: the key goes in line as a key of the pseudo-device [`TYPED_DEVICE`], as though
//!   read from a keyboard when the TYPE was, and comes back as KEY flagged [`KEY_TYPED`], a press
//!   flagged [`KEY_ASK`] too, to be decided as any key is: a press the client keeps does not go out,
//!   and one it passes does, its repeats and release following it. So a chord of the client's own,
//!   typed from another computer, is the client's command. The KEY is numbered as every KEY is and
//!   comes before the TYPED that answers its TYPE; a press left unanswered is passed on at its bound
//!   and EXPIRED says so, as for any press. A TYPE refused at once is sent as no KEY.
//! - [`TYPE_INJECT`]: the key goes in line already passed, and no KEY comes back for it.
//!
//! Either way it waits its turn by the rules of point 5, as a key of TYPED_DEVICE: a typed press goes
//! out only once every press read before it has been decided, a typed release of a key that is not a
//! modifier may go ahead of presses still waiting, and the release of a modifier keeps its place. A
//! key typed down and the same key held down on a keyboard are one key to the virtual keyboard, which
//! has it up only once both are let go of, as the X server has a key typed through XTEST that is
//! already held.
//!
//! Each TYPE is answered by one TYPED: its tag, the sequence number of the KEY it was sent as (0 when
//! none was), and the outcome:
//! - [`TYPED_OUT`]: it went on the virtual keyboard;
//! - [`TYPED_KEPT`]: it was sent as KEY and the client kept it, or, for a release, kept its press;
//! - [`TYPED_REFUSED_STATE`]: the helper is not capturing for a client whose session is in front;
//! - [`TYPED_REFUSED_KEY`]: the helper does not type that code, or not at that moment, by the rules
//!   below;
//! - [`TYPED_REFUSED_FULL`]: too many typed keys are waiting, or have come too fast;
//! - [`TYPED_NOT_DOWN`]: a release of a key the client has not typed down, or, as its turn comes,
//!   of one whose press was refused as it went out;
//! - [`TYPED_LOST`]: the helper let go before the key went out, and it never will.
//!
//! A refused key goes nowhere and takes no place in line. TYPED comes as soon as the key's fate is
//! known: at once for a refusal, as the key goes out or is kept, and for a lost one as the helper
//! lets go, before the RELEASED that follows.
//!
//! What the helper types, and when:
//! - Only while it captures for a client whose session is in front, with its virtual keyboard taken
//!   up. This is checked again as each typed key goes out, not only as its TYPE comes, so that a key
//!   typed for one session never lands in another's, a login screen's or a console. After STOP,
//!   after the emergency chord, while the virtual keyboard settles and in the background the answer
//!   is TYPED_REFUSED_STATE. How many keyboards are held does not matter, so typing works where the
//!   only keyboard is one the helper leaves alone.
//! - Only the codes that source/linuxPlatform/keys/keyMap.py names in its FIXED, NUMPAD and LAYOUT
//!   tables, without KEY_SLEEP (142), which are [`TYPEABLE`]. Never
//!   KEY_POWER (116), KEY_SUSPEND (205), KEY_POWER2 (0x164) or KEY_RESTART (0x198): logind takes
//!   the virtual keyboard's power keys as the machine's.
//! - No press of a key the client has typed down and not yet released, which is answered
//!   TYPED_REFUSED_KEY: a key goes down once, and its one release brings it up.
//! - Never a press of SysRq (99) while an Alt is down on the virtual keyboard, nor of an Alt while
//!   SysRq is down there. And never any typed press while the kernel's SysRq handler may be active
//!   for the virtual keyboard: from a press of SysRq that went out there while an Alt was down
//!   there, whoever's keys they were, until no Alt is down there any more. The kernel keeps that
//!   state for each input device, makes it active at a press of SysRq while an Alt is down, ends it
//!   only when that Alt is let go of, and meanwhile takes every press on the device as a SysRq
//!   command: Alt+Print, a screenshot of the window on many desktops, is SysRq to the kernel, and
//!   while the user still holds that Alt a typed b would restart the machine where the kernel
//!   allows that command. The user's own keys share the virtual keyboard, so it can be their press
//!   that makes it active. These are checked as the TYPE comes and again as the typed press goes
//!   out, since keys ahead of it in line may change what is down; a press they refuse at either
//!   moment goes nowhere and is answered TYPED_REFUSED_KEY. A typed release is never refused by
//!   them, since a release is no command. So no typed press is taken as a SysRq command, and no
//!   typed SysRq makes the handler active.
//! - At most [`TYPED_WAITING_LIMIT`] typed keys in line at once, and no more than
//!   [`TYPED_PER_SECOND`] a second over time, in bursts of up to [`TYPED_BURST`]. The release of a
//!   key typed down counts toward both, and is never refused by them: refused, it would leave the
//!   key down on the virtual keyboard, repeating, and there are never more of them waiting than
//!   the codes the helper types.
//! - Whenever the helper lets go, for whatever reason, typed keys not yet out are dropped and
//!   answered TYPED_LOST, never put out, unlike the user's own keys still waiting: a key sent for
//!   one moment must not land in the next. Keys typed down are released with every other key the
//!   virtual keyboard has down.
//! - Typed keys never count toward the emergency chord, nor against it.
//! - An unanswered TYPE_DECIDE press counts toward UNANSWERED_SPAN as any press does, and WAIT, with
//!   FEATURE_WAIT, holds it as it holds any press.
//!
//! A value other than 0 or 1, a mode other than these two, or a code the virtual keyboard cannot
//! send ([`is_virtual_key`]) is malformed and ends the connection. A
//! key the rules above refuse is answered with TYPED and the connection is kept, since dropping the
//! client would let go of the keyboards.
//!
//! ## The late pass, with FEATURE_LATE_PASS
//!
//! For a modifier the client kept, such as Alt held with the screen reader's own modifier key, that
//! a key it then passes needs: Alt+Tab, when Alt went down under the screen reader's key. LATE_PASS
//! names a kept press and then a press waiting for its verdict. The kept key goes on the virtual
//! keyboard immediately before the waiting press, in that press's place in line and whatever
//! becomes of it, and its release, read already or still to come, is passed as though its press had
//! been. The client sends it just before the VERDICT that passes the waiting press.
//! - Malformed, and the end of the connection, is only what the client knows as it sends: a
//!   sequence number of 0 or one never sent; a first that is not a press of one of the
//!   [`MODIFIERS`] but Caps Lock, or is flagged [`KEY_TYPED`], or that an
//!   earlier LATE_PASS named already; a second that is not a press flagged [`KEY_ASK`]. The helper
//!   remembers what it sent as the last [`LATE_PASS_RECALL`] KEYs; a LATE_PASS naming a key sent
//!   before those, as either, changes nothing and is not judged malformed, since the helper can no
//!   longer tell.
//! - What else would keep it from applying can change while it is on its way, so it changes
//!   nothing, as a late VERDICT does not: the first was not kept after all (the client passed it,
//!   or it was passed at its bound with EXPIRED and a keep that came after was ignored); its key
//!   was not down when the second was read (pressed after it, or let go of before it); or the
//!   second is no longer waiting for its verdict (answered, passed at its bound, or let go of). The
//!   waiting press then goes out alone, or has gone already, and the kept key stays kept, its
//!   release with it.
//! - A kept key let go of after the second was read, before or after the LATE_PASS came, still goes
//!   out just before the second, and its release behind it: a modifier's release waits in line
//!   behind every press read before it.
//! - No message answers LATE_PASS, whether it changed anything or not.
//! - If the helper lets go before the waiting press's turn, the kept key never goes out, and a
//!   press kept before a let-go never counts as kept for a LATE_PASS after it.
//! - Several LATE_PASSes may name one waiting press, one for each kept modifier: Control and Alt
//!   held under the screen reader's key, then Tab. Each that applies goes out just before the
//!   press, in the order the LATE_PASSes came.
//!
//! TYPE_INJECT would not do: an injected key joins the end of the line, after the press it has to
//! come before. LATE_PASS also puts out no key but one the user is holding.
//!
//! ## The virtual keyboard seen, with FEATURE_VIRTUAL_SEEN
//!
//! Whether the desktop took up the virtual keyboard, where nothing else tells: a compositor that
//! opens a new keyboard writes lock lights to it. The kernel passes a light on to a device only when
//! it changes, so for a client granted the feature, a virtual keyboard made for its START starts with
//! every light on, for the compositor's write to change at least one: no desktop has every light lit,
//! Compose and Kana among them. The helper ignores the echo of its own write. Nothing of the lights is
//! reported, nor shown on the real keyboards, while the virtual keyboard settles. At
//! [`VIRTUAL_SETTLE`] the lights are left as the desktop wrote them, and are LOCKS only when one is
//! on, as with no probe they would have been; with no write they are put back to none, as a new
//! keyboard has them. VIRTUAL then says, once for each client, before any keyboard is grabbed for it:
//! - [`VIRTUAL_SEEN`]: something wrote the lights, Compose off, before VIRTUAL_SETTLE;
//! - [`VIRTUAL_UNSEEN`]: nothing did by then;
//! - [`VIRTUAL_OLD`]: nothing can be seen, as the virtual keyboard was made before this client's
//!   START, or its session left the front or the client asked to stop while it settled.
//!
//! What desktops write, measured in November 2026: GNOME's mutter writes the seat's locks, every
//! light, as it takes a keyboard up, some 0.06 s after it is made; sway writes every light off,
//! whatever the locks; KWin and the X server write only while a lock is on, and then every light. So
//! SEEN proves the keyboard is read. UNSEEN proves nothing on KWin or X with every lock off, nor on a
//! desktop never measured; it means the keyboard is not read only where the desktop writes whatever
//! the locks are. The kernel's own lock triggers also write the console's locks to the virtual
//! keyboard, as it is made and whenever another keyboard is added, but never Compose, which every
//! desktop writes off: so only a write that leaves Compose off counts as the desktop's.
//!
//! # Pointer movement and buttons
//!
//! A HELLO requesting FEATURE_POINTER asks for a separate, absolute pointing device. WELCOME
//! grants it only if the helper can create that device. A keyboard-only client gets no pointer.
//! The client sends at most one pointer request at a time. It must wait for POINTED_OUT before
//! sending an action that relies on the last one, such as a click after a move. The helper never
//! queues moves or clicks for a later capture or session.
//!
//! POINTED echoes the client's tag. OUT means the frame reached the kernel, not that any particular
//! window received it. REFUSED_STATE means the helper is not capturing in front or the pointer is
//! still settling. REFUSED_BUTTON covers a repeated press or a press during SysRq. REFUSED_FULL
//! means the independent pointer rate limit was reached. A release bypasses both restrictions.
//! NOT_DOWN means the button was already up. LOST means the pointer failed and is unavailable for
//! the rest of the connection. Whenever capture ends, all held buttons are released. A disconnect
//! also destroys the pointer. Neither device failure nor a slow pointer startup delays keyboard
//! capture.
//!
//! # Time bounds
//!
//! Every wait the helper makes has a bound, named here with the reasoning for its value. WELCOME
//! carries the ones the client has to keep, so that it need not copy them.

constexpr auto SOCKET_PATH = "/run/linda-keyd/socket";
constexpr auto POLKIT_ACTION = "io.github.mudb0y.linda.keyd.capture";
constexpr uint16_t PROTOCOL_VERSION = 1;

/// The longest the helper waits for the verdict on a press before it passes the key on by itself.
/// Every key the client does not keep waits for its answer, so this is the most a slow client can
/// add to a keystroke, while the usual cost is one round trip over the socket and the client's own
/// decision, well under a millisecond plus whatever the client takes. A hundred milliseconds is
/// what Linda's X route already allows NVDA for a captured key (CAPTURE_TIMEOUT in
/// source/linuxPlatform/keys/x11.py), and it is about where a delay in typing starts to be felt. It
/// is also far beyond any delay of a working client, its garbage collector and Python's five
/// millisecond thread switch included, so a key that reaches it means the client is in trouble,
/// not merely busy. Each key's bound runs from its own reading, so no key ever waits longer than
/// this however many are queued before it.
constexpr auto VERDICT_TIMEOUT = 100ms;
/// The longest the helper holds a press the client answered with WAIT, from the press's reading,
/// before it passes the key on by itself. The X route holds a key up to 100 ms for NVDA's answer and
/// up to half a second for NVDA's focus to follow the X focus into a document (DOCUMENT_WAIT in
/// source/linuxPlatform/keys/x11.py); the client's own clock starts a little after the helper read
/// the key, and 600 ms covers both with room. It is also well inside the watchdog's bound on a key
/// in line, STALL_LIMIT and VERDICT_TIMEOUT from its reading, so that a held key is never taken for
/// a stall. Not carried in WELCOME, whose layout is fixed in version 1: a client that asks for
/// FEATURE_WAIT takes it from here.
constexpr auto VERDICT_WAIT_TIMEOUT = 600ms;
/// The longest the client may stay silent once admitted. Half a second is the interval Linda's X
/// route feeds its own guard at (HEARTBEAT_INTERVAL in x11.py), and cheap at four messages to the
/// timeout.
constexpr auto HEARTBEAT_INTERVAL = 500ms;
/// Silence from the client after which the helper lets go of everything and drops it. Two seconds
/// is what Linda's X guard waits (GUARD_SILENCE in x11.py): four missed heartbeats, so a client
/// held up by a garbage collection or a burst of disk work is not thrown off, yet short enough
/// that a hung reader leaves keys delayed rather than lost for no more than two seconds, since
/// meanwhile each key is passed on after VERDICT_TIMEOUT anyway.
constexpr auto HEARTBEAT_TIMEOUT = 2s;
/// The rule that drops a client which is alive but keeps failing to answer, which would otherwise
/// leave every key a tenth of a second late and every one of its commands run twice, by the client
/// and by the application. Taking presses in the order they were read:
/// - a press passed on at its bound, unanswered, joins the run of the press before it when there is
///   one and it was read no more than [`UNANSWERED_GAP`] before this one; otherwise it starts a new
///   run;
/// - a press answered in time ends the run, as does letting go;
/// - when a press joins a run so that the run spans this long, from the reading of its first press
///   to the bound of this one, the helper lets go and drops the client.
///
/// A second is long enough for a pause of a working client, such as a garbage collection over a
/// burst of fast typing, not to be taken for a hang.
constexpr auto UNANSWERED_SPAN = 1s;
/// The longest time between the readings of two unanswered presses that keeps them in one run. One
/// second, as the span: while someone types, keys come far closer together than that, so a client
/// that fails every key is dropped after a second of typing, while two failures further apart are
/// two separate slow moments of a working client, which cost those two keys their tenth of a second
/// and nothing more. A client that has hung outright is dropped by the heartbeat; one that fails
/// only an occasional key between pauses of more than a second keeps its place, with each such key
/// passed on late.
constexpr auto UNANSWERED_GAP = 1s;
/// How long a new connection has to send HELLO. One client at a time is served, so a connection
/// that says nothing would otherwise keep the place of the client that should have it.
constexpr auto HELLO_TIMEOUT = 2s;
/// The longest the helper waits for logind and polkit to admit a client before it turns it away.
/// polkit may have to be started by the bus and its rules engine run on the first question, which
/// can take a second or two on a loaded machine; a client turned away may ask again.
constexpr auto ADMISSION_TIMEOUT = 5s;
/// The bound on each call to logind or polkit, so that a hung service holds up neither the
/// admission of the next client nor the following of the active session for long.
constexpr auto DBUS_CALL_TIMEOUT = 3s;
/// How often the helper asks logind which session is in front even without being told of a
/// change, in case a signal is lost. Within this time a missed switch of sessions is caught, after
/// which the keys of a session that is no longer in front stop going to its client.
constexpr auto SESSION_RECHECK = 2s;
/// How long the helper waits before connecting to the system bus again after losing it.
constexpr auto DBUS_RETRY = 2s;
/// How long a new virtual keyboard has to appear, as an event node udev has processed, before the
/// helper gives it up and never grabs on it. udev takes milliseconds; five seconds leaves room for a
/// machine that is busy starting up.
constexpr auto VIRTUAL_APPEAR_TIMEOUT = 5s;
/// How long after the virtual keyboard has appeared the helper waits before the first grab, for
/// the X server or the compositor to open it. A key passed on before then would be lost, and its
/// release might come to a desktop that saw the press on the real keyboard. The kernel's own uinput
/// example waits one second for this. It is paid once in the helper's life, when the first client
/// starts capturing.
constexpr auto VIRTUAL_SETTLE = 1s;
/// How often the helper looks again whether every key of a keyboard it wants to grab is up. A key
/// down as the grab is taken would stay down in the desktop for ever, since its release would come
/// to the helper alone, so a keyboard is grabbed only when all its keys are up, however long that
/// takes. Fifty milliseconds is shorter than a keystroke.
constexpr auto KEYS_UP_RETRY = 50ms;
/// How often the helper tries again to grab a keyboard another program holds.
constexpr auto BUSY_RETRY = 2s;
/// How often, while capturing, the helper looks for keyboards that came or went in case a
/// notification of the device directory was missed.
constexpr auto RESCAN_INTERVAL = 5s;
/// The longest the helper's loop sleeps while it holds a keyboard, so that the watchdog sees it
/// turn over even when no key comes.
constexpr auto LOOP_TICK = 200ms;
/// How long the helper's loop may go without turning over, or the oldest key in line may stay
/// undecided beyond its verdict bound, while a keyboard is held, before the watchdog thread lets
/// go of every keyboard and ends the helper. Five ticks of the loop, so that a loop held up by the
/// scheduler under load is not taken for a hung one; well short of the systemd watchdog, which
/// covers the watchdog thread itself.
constexpr auto STALL_LIMIT = 1s;
/// How long after logind has said the machine woke a late wake is still taken for the sleep's: the
/// processes thaw before logind says so, and the loop may be woken late once more after it.
constexpr auto SLEEP_GRACE = 2s;
/// How often a freeze of the whole process that logind did not announce is forgiven: once, so that
/// a sleep that went round logind does not count against the client or make the watchdog thread end
/// the helper, and not again within this, so that a machine starved of the processor, which wakes
/// every thread late at every turn, gains a hung client a single late wake and no more.
constexpr auto FREEZE_FORGIVEN_EVERY = 60s;
/// systemd's watchdog timeout while the machine sleeps, set before sleep and put back on waking,
/// when the helper holds nothing. Ten minutes: the processes are frozen only while devices suspend
/// and resume, seconds and not minutes, and a helper that hangs meanwhile is still caught.
constexpr auto SLEEP_WATCHDOG = 600s;
/// How often the watchdog thread looks at the loop.
constexpr auto WATCHDOG_CHECK = 100ms;
/// A sleep of WATCHDOG_CHECK that the watchdog thread finds took longer than this means the whole
/// process was stopped, not the loop alone: frozen while the machine suspended and resumed, which
/// the monotonic clock counts, or starved of the processor. Every thread wakes together then, so
/// the loop is given STALL_LIMIT afresh from that moment rather than judged by a turn it could not
/// have made. Half of STALL_LIMIT, five times the sleep, is beyond any ordinary lateness of a
/// sleeping thread.
constexpr auto WATCHDOG_FROZEN = 500ms;

/// The most connections at once that have not been admitted yet. Any more are closed at once.
constexpr size_t MAX_CALLERS = 4;
/// The most connections the loop accepts in one turn; the rest wait in the socket's backlog for the
/// next. Any local user may connect, and each connection costs the loop an accept, a look at the
/// caller's credentials and often a refusal, so without a bound a few processes connecting without
/// pause would keep the loop from the keyboards until the watchdog ended the helper. As many as may
/// wait to be admitted, so that a burst of rightful callers is not held up.
constexpr size_t ACCEPTS_PER_TURN = MAX_CALLERS;
/// The most refusals the log has a line each for within [`REFUSAL_LOG_SPAN`]; the rest are counted,
/// and the count is logged when the span ends. Any local user can be turned away as often as they
/// connect, and a line each would let them use up the journal's allowance for the helper, so that
/// what it logs about the keyboards would be lost. Ten is more than a client retrying ever needs.
constexpr size_t REFUSALS_LOGGED = 10;
constexpr auto REFUSAL_LOG_SPAN = 60s;
/// The most messages the helper keeps for a client that is not reading them, beyond what the
/// socket holds; past this the client is taken for hung and dropped.
constexpr size_t OUTBOX_LIMIT = 512;
/// The largest message either side sends, text included.
constexpr size_t MAX_MESSAGE = 256;

/// TYPE and TYPED: the client types keys through the virtual keyboard.
constexpr uint32_t FEATURE_TYPING = 1;
/// VERDICT [`VERDICT_WAIT`]: the client may hold a press for its answer up to
/// [`VERDICT_WAIT_TIMEOUT`] instead of [`VERDICT_TIMEOUT`].
constexpr uint32_t FEATURE_WAIT = 2;
/// LATE_PASS: a kept modifier goes on the virtual keyboard ahead of a press the client passes.
constexpr uint32_t FEATURE_LATE_PASS = 4;
/// VIRTUAL: whether the desktop wrote the lights of a new virtual keyboard.
constexpr uint32_t FEATURE_VIRTUAL_SEEN = 8;
/// SET_CONTROLLER and CONTROLLER_INPUT: the helper watches game controllers without grabbing them
/// and tells the client when a button is pressed or a stick or trigger crosses the dead zone.
constexpr uint32_t FEATURE_CONTROLLER = 16;
/// POINTER_MOVE, POINTER_BUTTON and POINTED, available only with a dedicated pointer.
constexpr uint32_t FEATURE_POINTER = 32;
/// Features this helper knows how to grant.
constexpr uint32_t FEATURES_KNOWN =
	FEATURE_WAIT | FEATURE_TYPING | FEATURE_LATE_PASS | FEATURE_VIRTUAL_SEEN | FEATURE_CONTROLLER | FEATURE_POINTER;
/// How many of the KEYs last sent the helper remembers, with [`FEATURE_LATE_PASS`], to judge a
/// LATE_PASS by. A client names a press it has just been sent as the second, one still waiting
/// for its verdict, and as the first a modifier the user is still holding; a thousand KEYs is some
/// five hundred keys typed with that modifier held, far beyond a chord, while the memory stays a
/// few dozen kilobytes however long the client is served. Repeats are KEYs too, the held
/// modifier's own among them: at the kernel's default rate a modifier held alone for half a
/// minute is forgotten, and a LATE_PASS naming it then changes nothing.
constexpr size_t LATE_PASS_RECALL = 1024;
/// The device number of keys the client types with [`TYPE_DECIDE`]. Real keyboards are numbered as
/// the kernel numbers input devices, which never comes near this.
constexpr uint32_t TYPED_DEVICE = UINT32_MAX;
/// The most typed keys in line at once, with [`FEATURE_TYPING`]; beyond it a typed press is answered
/// [`TYPED_REFUSED_FULL`]. Someone typing from another computer has a few keys on the way at a time,
/// and the line has no other bound, so this keeps a client gone wrong from filling the helper's
/// memory with keys that would all go out.
constexpr size_t TYPED_WAITING_LIMIT = 64;
/// How many typed keys a second the helper takes over time, presses and releases each counted, and
/// how many it takes at once after a pause: a bucket of [`TYPED_BURST`] filled at this rate, a typed
/// press that finds it empty answered [`TYPED_REFUSED_FULL`]. Far beyond anyone typing, even a short
/// string sent at once, yet a client gone wrong cannot type pages a second into whatever has the
/// focus.
constexpr uint32_t TYPED_PER_SECOND = 100;
constexpr uint32_t TYPED_BURST = 200;
/// Independent bucket for client-requested moves and buttons. A release can always go out.
constexpr uint32_t POINTER_PER_SECOND = 100;
constexpr uint32_t POINTER_BURST = 100;
constexpr uint16_t POINTER_MAX = 65535;

/// The press wants a verdict.
constexpr uint8_t KEY_ASK = 0x01;
/// Made by the helper rather than read from the keyboard: the release of a key held down on a
/// keyboard that vanished, or whose events the kernel dropped, or, with [`KEY_ASK`], the press of
/// a modifier found down after the kernel dropped events.
constexpr uint8_t KEY_SYNTHETIC = 0x02;
/// A key the client typed with TYPE [`TYPE_DECIDE`], with [`FEATURE_TYPING`].
constexpr uint8_t KEY_TYPED = 0x04;

constexpr uint8_t KEY_RELEASE = 0;
constexpr uint8_t KEY_PRESS = 1;
constexpr uint8_t KEY_REPEAT = 2;

/// Lock light bits in LOCKS: bit n is the kernel's LED code n.
constexpr uint16_t LOCK_NUM = 1 << 0;
constexpr uint16_t LOCK_CAPS = 1 << 1;
constexpr uint16_t LOCK_SCROLL = 1 << 2;

// The client's messages.
/// `<BHI`: type, version, features asked for.
constexpr uint8_t HELLO = 0x01;
/// `<B`.
constexpr uint8_t START = 0x02;
/// `<B`.
constexpr uint8_t STOP = 0x03;
/// `<BQB`: type, sequence number of the press, 1 to keep it or 0 to pass it on; with
/// [`FEATURE_WAIT`], [`VERDICT_WAIT`] to hold it longer.
constexpr uint8_t VERDICT = 0x04;
/// The value of VERDICT that holds a press until [`VERDICT_WAIT_TIMEOUT`], with [`FEATURE_WAIT`].
constexpr uint8_t VERDICT_WAIT = 2;
/// `<BI`: type, a counter of the client's choosing, echoed back.
constexpr uint8_t HEARTBEAT = 0x05;
/// `<BIHBB`, with [`FEATURE_TYPING`]: type, a tag of the client's choosing, the evdev key code, 1 to
/// press or 0 to release, and the mode, [`TYPE_DECIDE`] or [`TYPE_INJECT`].
constexpr uint8_t TYPE = 0x06;
/// TYPE's mode in which the key comes back as KEY, flagged [`KEY_TYPED`], to be decided.
constexpr uint8_t TYPE_DECIDE = 0;
/// TYPE's mode in which the key goes in line already passed.
constexpr uint8_t TYPE_INJECT = 1;
/// `<BQQ`, with [`FEATURE_LATE_PASS`]: type, the sequence number of a press the client kept, then
/// that of the press waiting for its verdict which the kept key goes out just before.
constexpr uint8_t LATE_PASS = 0x07;
/// `<BBB`, with [`FEATURE_CONTROLLER`]: type, mode ([`CONTROLLER_OFF`], [`CONTROLLER_BUTTONS`] or
/// [`CONTROLLER_BUTTONS_AND_STICKS`]), and stick dead zone in percent (0 to 95).
constexpr uint8_t SET_CONTROLLER = 0x08;
constexpr uint8_t CONTROLLER_OFF = 0;
constexpr uint8_t CONTROLLER_BUTTONS = 1;
constexpr uint8_t CONTROLLER_BUTTONS_AND_STICKS = 2;
/// `<BIHH`: tag, x and y. Both axes run from 0 to POINTER_MAX across the entire desktop.
constexpr uint8_t POINTER_MOVE = 0x09;
/// `<BIBB`: tag, button, then 1 to press or 0 to release.
constexpr uint8_t POINTER_BUTTON = 0x0A;
constexpr uint8_t POINTER_LEFT = 1;
constexpr uint8_t POINTER_RIGHT = 2;
constexpr uint8_t POINTER_MIDDLE = 3;

// The helper's messages.
/// `<BHIHHHH`: type, version, features granted, then in milliseconds VERDICT_TIMEOUT,
/// HEARTBEAT_INTERVAL, HEARTBEAT_TIMEOUT and UNANSWERED_SPAN.
constexpr uint8_t WELCOME = 0x81;
/// `<BBH` and text: type, reason, the protocol version the helper speaks, then what happened in
/// words, for the client's log.
constexpr uint8_t GOODBYE = 0x82;
/// `<BQIHBB`: type, sequence number, device, key code, value, flags. The sequence number counts
/// the KEYs the helper sends this client, from 1. The device is the kernel's
/// number of the input device (N in /sys/class/input/inputN). The code is the kernel's evdev key
/// code, an X key code less 8. The value is [`KEY_RELEASE`], [`KEY_PRESS`] or [`KEY_REPEAT`]; the
/// flags are [`KEY_ASK`], [`KEY_SYNTHETIC`] and [`KEY_TYPED`].
constexpr uint8_t KEY = 0x83;
/// `<BQ`: type, sequence number of a press passed on without a verdict.
constexpr uint8_t EXPIRED = 0x84;
/// `<BB`: type, reason.
constexpr uint8_t RELEASED = 0x85;
/// `<BIBB` and the device's name: type, device, status, and for IGNORED why.
constexpr uint8_t DEVICE = 0x86;
/// `<BH`: type, the lock lights that are on, [`LOCK_NUM`], [`LOCK_CAPS`], [`LOCK_SCROLL`] and the
/// other LED codes' bits. They are what the X server, the compositor or the console, whichever owns
/// the locks, last set on the helper's virtual keyboard, which the helper also shows on the real
/// keyboards' lights. It comes only while the client's session is in front and of lights that
/// session set, and again when the helper captures again, with what changed meanwhile.
constexpr uint8_t LOCKS = 0x87;
/// `<BI`: type, the counter of the client's HEARTBEAT.
constexpr uint8_t HEARTBEAT_ECHO = 0x88;
/// `<BIQB`, with [`FEATURE_TYPING`]: type, the tag of the TYPE it answers, the sequence number of
/// the KEY that TYPE was sent as or 0, and the outcome, one of the TYPED_ values.
constexpr uint8_t TYPED = 0x89;
/// TYPED's outcomes, as the module's text gives them.
constexpr uint8_t TYPED_OUT = 1;
constexpr uint8_t TYPED_KEPT = 2;
constexpr uint8_t TYPED_REFUSED_STATE = 3;
constexpr uint8_t TYPED_REFUSED_KEY = 4;
constexpr uint8_t TYPED_REFUSED_FULL = 5;
constexpr uint8_t TYPED_NOT_DOWN = 6;
constexpr uint8_t TYPED_LOST = 7;
/// `<BB`, with [`FEATURE_VIRTUAL_SEEN`]: type, and [`VIRTUAL_SEEN`], [`VIRTUAL_UNSEEN`] or
/// [`VIRTUAL_OLD`].
constexpr uint8_t VIRTUAL = 0x8A;
constexpr uint8_t VIRTUAL_SEEN = 1;
constexpr uint8_t VIRTUAL_UNSEEN = 2;
constexpr uint8_t VIRTUAL_OLD = 3;
/// `<BB`, with [`FEATURE_CONTROLLER`]: type, and [`CONTROLLER_KIND_BUTTON`] or
/// [`CONTROLLER_KIND_AXIS`].
constexpr uint8_t CONTROLLER_INPUT = 0x8B;
constexpr uint8_t CONTROLLER_KIND_BUTTON = 1;
constexpr uint8_t CONTROLLER_KIND_AXIS = 2;
/// `<BIB`: tag of the move or button request, then the outcome.
constexpr uint8_t POINTED = 0x8C;
constexpr uint8_t POINTED_OUT = 1;
constexpr uint8_t POINTED_REFUSED_STATE = 2;
constexpr uint8_t POINTED_REFUSED_BUTTON = 3;
constexpr uint8_t POINTED_REFUSED_FULL = 4;
constexpr uint8_t POINTED_NOT_DOWN = 5;
constexpr uint8_t POINTED_LOST = 6;

/// Why the helper let go of every keyboard.

enum class Released : uint8_t {
	/// The client sent STOP.
	Stopped = 1,
	/// The emergency chord.
	Emergency = 2,
	/// The client's session is no longer the one in front. The helper lets go the moment the
	/// kernel puts in front another console than that of the session logind last named, before
	/// logind has said what changed, so that nothing typed on another console, a password perhaps,
	/// comes to the client. It captures again by itself only once logind says the client's session
	/// is in front, never on the kernel's word alone.
	///
	/// The same comes when logind says the machine is going to sleep, and the helper captures again
	/// by itself once logind says it has woken, if the client's session is in front. Every process
	/// may have been frozen for seconds in between, the client's among them, which the helper does
	/// not hold against the client's heartbeat; a client should not hold it against the helper's
	/// echoes either.
	Background = 3,
	/// The virtual keyboard could not be made, did not appear, or stopped taking keys. START tries
	/// to make it again.
	VirtualKeyboard = 4,
	/// The helper cannot tell which session is in front, because it lost the system bus or logind.
	/// It captures again by itself once it can.
	SessionUnknown = 5,
};

/// Why the helper is closing the connection.

enum class Goodbye : uint8_t {
	/// The client speaks another version; the message carries the one the helper speaks.
	Version = 1,
	/// The client is not a process of the session in front on seat0.
	NotInFront = 2,
	/// polkit does not allow the client the action.
	NotAuthorized = 3,
	/// Another client of the session in front is being served.
	Busy = 4,
	/// logind or polkit could not be asked, or did not answer in time.
	NoAnswer = 5,
	/// No HELLO in time, or no message for HEARTBEAT_TIMEOUT.
	Silent = 6,
	/// The client sent a message the protocol does not allow; the text says which.
	Malformed = 7,
	/// The client left presses unanswered for UNANSWERED_SPAN.
	Unanswered = 8,
	/// A client of the session now in front took this one's place.
	Replaced = 9,
	/// The client did not read what the helper sent it.
	Overflow = 10,
	/// Too many connections were waiting to be admitted.
	TooMany = 11,
};

/// What became of a keyboard.

enum class DeviceStatus : uint8_t {
	/// Grabbed: its keys come to the client.
	Held = 1,
	/// A key on it is down, and it is grabbed once all are up.
	Waiting = 2,
	/// Another program holds it; the helper tries again every BUSY_RETRY.
	Busy = 3,
	/// It vanished. Every key it held down has been released, and the client has been sent a
	/// release, flagged SYNTHETIC, for each.
	Gone = 4,
	/// It looks like a keyboard but the helper will not take it; the detail says why.
	Ignored = 5,
};

/// Why a keyboard is IGNORED.

enum class Ignored : uint8_t {
	/// It is also a pointer or a touch device, which the helper does not pass on.
	Pointer = 1,
	/// It also has switches, such as a tablet mode switch.
	Switches = 2,
	/// It has buttons the virtual keyboard cannot pass on.
	Buttons = 3,
	/// It is a virtual device of some other program, such as another key remapper's, which the
	/// helper never grabs so that two such programs cannot feed each other's keys round for ever.
	Virtual = 4,
	/// It belongs to another seat.
	OtherSeat = 5,
};

struct Key {
	uint64_t seq;
	uint32_t device;
	uint16_t code;
	uint8_t value, flags;
};

// Decode only after validating the exact packet length and the connection's negotiated features.
struct Request {
	uint8_t kind = 0;
	uint16_t version = 0;
	uint32_t features = 0;
	uint64_t seq = 0, waiting = 0;
	uint32_t counter = 0, tag = 0;
	uint16_t code = 0, x = 0, y = 0;
	uint8_t value = 0, mode = 0, deadzone = 0, button = 0;
	std::string_view error;
};
using Bytes = std::span<const uint8_t>;
using Packet = std::vector<uint8_t>;
Request decode(Bytes data, uint32_t features);
Packet welcome(uint32_t features);
Packet goodbye(Goodbye reason, std::string_view text);
Packet encode(Key key);
Packet expired(uint64_t seq);
Packet released(Released reason);
Packet deviceStatus(uint32_t device, DeviceStatus status, uint8_t detail = 0, std::string_view name = {});
Packet locks(uint16_t leds);
Packet echo(uint32_t counter);
Packet pointed(uint32_t tag, uint8_t outcome);
Packet typed(uint32_t tag, uint64_t seq, uint8_t outcome);
} // namespace keyd
