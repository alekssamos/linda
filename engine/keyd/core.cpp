#include "core.hpp"
namespace keyd {
namespace {
constexpr uint16_t pointerButtons[] = {BTN_LEFT, BTN_RIGHT, BTN_MIDDLE};
constexpr std::string_view busy = "another client of the session in front is being served";
bool modifier(uint16_t code) {
	return std::ranges::find(MODIFIERS, code) != std::end(MODIFIERS);
}
bool alt(uint16_t code) {
	return code == KEY_LEFTALT || code == KEY_RIGHTALT;
}
Events releases(const KeySet &buttons) {
	Events result;
	for (uint16_t c = 0; c < KEY_CNT; ++c) {
		if (buttons[c]) {
			result.push_back({EV_KEY, c, 0});
		}
	}
	return result;
}
} // namespace

bool Core::holding() const {
	return (client && client->pointer.down.any()) ||
		   std::ranges::any_of(keyboards, [](auto &p) { return p.second.state == DeviceStatus::Held; }) ||
		   std::ranges::any_of(pressed, [](auto n) { return n > 0; });
}
std::optional<Time> Core::oldestUndecided() const {
	if (!line.empty() && line.front().press && !line.front().verdict) {
		return line.front().arrival;
	}
	return {};
}
std::vector<Source> Core::pollSet() const {
	std::vector<Source> result;
	if ((capturing || watchingControllers()) && devices.watchFd() >= 0) {
		result.push_back({Source::Watch, devices.watchFd()});
	}
	if (virt) {
		result.push_back({Source::Virtual, virt->fd()});
	}
	for (auto &[n, k] : keyboards) {
		result.push_back({Source::Keyboard, k.device->fd(), n});
	}
	for (auto &[n, c] : controllers) {
		result.push_back({Source::Controller, c.device->fd(), n});
	}
	return result;
}
std::optional<Time> Core::nextWake() const {
	std::optional<Time> wake;
	auto at = [&](Time t) {
		if (!wake || t < *wake) {
			wake = t;
		}
	};
	if (client && !asleep) {
		at(client->lastHeard + HEARTBEAT_TIMEOUT);
	}
	for (auto &[id, c] : callers) {
		if (c.admitting) {
			at(*c.admitting + ADMISSION_TIMEOUT);
		} else if (!asleep) {
			at(c.since + HELLO_TIMEOUT);
		}
	}
	if (settling) {
		at(settling->nextWake());
	}
	if (client && client->pointer.settling) {
		at(client->pointer.settling->nextWake());
	}
	for (auto &[n, k] : keyboards) {
		if (k.state != DeviceStatus::Held) {
			at(k.retry);
		}
	}
	if (!line.empty()) {
		at(line.front().bound());
	}
	if ((capturing || watchingControllers()) && rescanAt) {
		at(*rescanAt);
	}
	if (refusals && refusals->unlogged) {
		at(refusals->since + REFUSAL_LOG_SPAN);
	}
	return wake;
}

std::string_view Core::notInFront(uint32_t uid) const {
	if (front.state == Front::Session && uid != front.uid) {
		return "the user is not the user of the session in front";
	}
	if (front.state == Front::Nobody) {
		return "no session is in front";
	}
	return {};
}
void Core::connected(ConnId conn, Peer peer, Time now) {
	// Even a caller which already hung up occupies its slot until the worker replies.
	size_t count = callers.size();
	for (auto id : asking) {
		if (!callers.contains(id)) {
			++count;
		}
	}
	if (count >= MAX_CALLERS) {
		refuse(conn, Goodbye::TooMany, "too many connections are waiting to be admitted", now);
	} else if (auto why = notInFront(peer.uid); !why.empty()) {
		refuse(conn, Goodbye::NotInFront, why, now);
	} else {
		callers.emplace(conn, Caller{peer, now});
	}
}
void Core::askWaiting() {
	if (front.state == Front::Unknown) {
		return;
	}
	for (auto &[id, c] : callers) {
		if (c.admitting && !c.asked) {
			c.asked = true;
			asking.insert(id);
			out.push_back({Output::Admit, id, {}, c.peer});
		}
	}
}
void Core::received(ConnId conn, Bytes data, Time now) {
	if (client && client->conn == conn) {
		auto req = decode(data, client->features);
		if (req.error.empty()) {
			clientSaid(req, now);
		} else {
			dropLater(Goodbye::Malformed, req.error);
		}
	} else if (auto it = callers.find(conn); it != callers.end()) {
		auto req = decode(data, 0);
		if (!req.error.empty() || req.kind != HELLO || it->second.admitting) {
			refuse(conn, Goodbye::Malformed, "expected a single HELLO before WELCOME", now);
		} else if (req.version != PROTOCOL_VERSION) {
			refuse(conn, Goodbye::Version, "the helper speaks protocol version 1", now);
		} else if (clientInFront()) {
			refuse(conn, Goodbye::Busy, busy, now);
		} else {
			it->second.admitting = now;
			it->second.features = req.features;
			askWaiting();
		}
	}
	settle(now);
}
void Core::disconnected(ConnId conn, Time now) {
	if (client && client->conn == conn) {
		log("the client, process " + std::to_string(client->peer.pid) + " of user " +
			std::to_string(client->peer.uid) + ", has gone");
		client->pointer.release();
		client.reset();
		if (capturing) {
			letGo({}, false, now);
		}
	}
	callers.erase(conn);
	settle(now);
}
void Core::admitted(ConnId conn, Admission result, Time now) {
	asking.erase(conn);
	auto it = callers.find(conn);
	if (it == callers.end() || !it->second.admitting) {
		return;
	}
	if (auto no = std::get_if<Refusal>(&result)) {
		refuse(conn, no->reason, no->text, now);
	} else if (clientInFront()) {
		refuse(conn, Goodbye::Busy, busy, now);
	} else {
		if (client) {
			dropClient(Goodbye::Replaced, "a client of the session now in front took this one's place", now);
		}
		auto features = it->second.features & FEATURES_KNOWN;
		client = Client{conn, it->second.peer, std::get<std::string>(std::move(result)), features, now};
		// Only an admitted client of the active session can ask for a pointer. Missing systemd
		// support or a failed device must leave every keyboard feature available.
		if (features & FEATURE_POINTER) {
			auto &pointer = client->pointer;
			if (!asleep && sessionInFront() == client->session) {
				pointer.device = devices.createPointer();
			}
			if (pointer.device) {
				pointer.settling = Settling{now, now};
				pointer.settle(now);
			}
			if (!pointer.device) {
				client->features &= ~FEATURE_POINTER;
			}
		}
		callers.erase(it);
		nextSeq = 1;
		told.clear();
		late.clear();
		sendClient(welcome(client->features));
		tellLocks();
		log("admitted process " + std::to_string(client->peer.pid) + " of user " +
			std::to_string(client->peer.uid) + ", of session " + printable(client->session));
	}
	settle(now);
}
void Core::frontChanged(Front next, Time now) {
	consoleMoved = false;
	if (next != front) {
		if (next.state == Front::Session) {
			if (next.vt != 0) {
				foundOn.reset();
			} else if (!foundOn || foundOn->first != next.id) {
				if (console) {
					foundOn.emplace(next.id, *console);
				} else {
					foundOn.reset();
				}
			}
		}
		if (next.state == Front::Session) {
			log("in front on seat0: Session { id: \"" + printable(next.id) +
				"\", uid: " + std::to_string(next.uid) + ", vt: " + std::to_string(next.vt) + " }");
		} else {
			log(next.state == Front::Unknown ? "in front on seat0: Unknown" : "in front on seat0: Nobody");
		}
		front = std::move(next);
	}
	for (auto it = callers.begin(); it != callers.end();) {
		auto &[id, c] = *it++;
		if (auto why = notInFront(c.peer.uid); !why.empty()) {
			refuse(id, Goodbye::NotInFront, why, now);
		}
	}
	askWaiting();
	settle(now);
}
void Core::sleeping(bool sleep, Time now) {
	if (asleep == sleep) {
		return;
	}
	asleep = sleep;
	if (!asleep) {
		woke = now;
		if (client) {
			client->lastHeard = now;
		}
		for (auto &[id, c] : callers) {
			c.since = std::max(c.since, now);
		}
	}
	settle(now);
}
bool Core::thawed(Time now) {
	if (!asleep && !(woke && now <= *woke + SLEEP_GRACE)) {
		if (forgiven && now < *forgiven + FREEZE_FORGIVEN_EVERY) {
			return false;
		}
		forgiven = now;
	}
	if (client) {
		client->lastHeard = std::max(client->lastHeard, now);
	}
	for (auto &[id, c] : callers) {
		c.since = std::max(c.since, now);
		if (c.admitting) {
			c.admitting = std::max(*c.admitting, now);
		}
	}
	for (auto &e : line) {
		e.arrival = std::max(e.arrival, now);
	}
	unanswered.reset();
	if (settling) {
		settling->thaw(now);
	}
	if (client && client->pointer.settling) {
		client->pointer.settling->thaw(now);
	}
	return true;
}
void Core::consoleChanged(uint32_t n, Time now) {
	console = n;
	if (front.state == Front::Session) {
		if (!front.vt) {
			if (!foundOn || foundOn->first != front.id) {
				foundOn.emplace(front.id, n);
			}
		} else if (front.vt != n) {
			if (!consoleMoved) {
				log("console " + std::to_string(n) + " is in front, before logind has said so");
			}
			consoleMoved = true;
		}
	}
	settle(now);
}
// A VT switch takes effect immediately, even while logind still reports the old
// session as active. A switch back also requires a fresh confirmation by logind.
std::optional<std::string> Core::sessionInFront() const {
	if (front.state != Front::Session) {
		return {};
	}
	if (!front.vt) {
		if (!console || (foundOn && foundOn->first == front.id && foundOn->second == console)) {
			return front.id;
		}
	} else if (!consoleMoved && (!console || *console == front.vt)) {
		return front.id;
	}
	return {};
}
bool Core::clientInFront() const {
	return client &&
		   (front.state == Front::Unknown || (front.state == Front::Session && client->session == front.id));
}
void Core::sendClient(Packet p) {
	if (client) {
		out.push_back({Output::Send, client->conn, std::move(p)});
	}
}
void Core::sendKey(Key key) {
	if (client && (client->features & FEATURE_LATE_PASS)) {
		recall(key);
	}
	sendClient(encode(key));
}
void Core::endRefusalSpan(Time now) {
	if (refusals && now >= refusals->since + REFUSAL_LOG_SPAN) {
		if (refusals->unlogged) {
			log("further refused connections were suppressed");
		}
		refusals.reset();
	}
}
void Core::refuse(ConnId conn, Goodbye reason, std::string_view text, Time now) {
	auto caller = callers.extract(conn);
	endRefusalSpan(now);
	if (!refusals) {
		refusals = Refusals{now};
	}
	if (refusals->logged < REFUSALS_LOGGED) {
		++refusals->logged;
		if (caller) {
			log("turned away process " + std::to_string(caller.mapped().peer.pid) + " of user " +
				std::to_string(caller.mapped().peer.uid));
		} else {
			log("turned away a connection");
		}
	} else {
		++refusals->unlogged;
	}
	out.push_back({Output::Send, conn, goodbye(reason, text)});
	out.push_back({Output::Close, conn});
}
void Core::dropLater(Goodbye reason, std::string_view text) {
	if (!dropPending) {
		dropPending = Refusal{reason, std::string(text)};
	}
}
void Core::dropClient(Goodbye reason, std::string_view text, Time now) {
	if (!client) {
		return;
	}
	auto conn = client->conn;
	client->pointer.release();
	client.reset();
	if (capturing) {
		letGo({}, false, now);
	}
	out.push_back({Output::Send, conn, goodbye(reason, text)});
	out.push_back({Output::Close, conn});
}
void Core::tick(Time now) {
	if (client && !asleep && now >= client->lastHeard + HEARTBEAT_TIMEOUT) {
		dropLater(Goodbye::Silent, "no message for 2000 ms");
	}
	for (auto it = callers.begin(); it != callers.end();) {
		auto &[id, c] = *it++;
		if (c.admitting && now >= *c.admitting + ADMISSION_TIMEOUT) {
			refuse(id, Goodbye::NoAnswer, "logind and polkit did not answer within 5000 ms", now);
		} else if (!c.admitting && !asleep && now >= c.since + HELLO_TIMEOUT) {
			refuse(id, Goodbye::Silent, "no HELLO within 2000 ms", now);
		}
	}
	endRefusalSpan(now);
	if (client) {
		client->pointer.settle(now);
	}
	settleVirtual(now);
	for (auto it = keyboards.begin(); it != keyboards.end();) {
		auto &[n, k] = *it++;
		if (k.state != DeviceStatus::Held && now >= k.retry) {
			tryGrab(n, now);
		}
	}
	if ((capturing || watchingControllers()) && rescanAt && now >= *rescanAt) {
		rescanAt = now + RESCAN_INTERVAL;
		if (capturing) {
			rescan(now);
		}
		if (watchingControllers()) {
			rescanControllers();
		}
	}
	advance(now);
	settle(now);
}
void Core::settle(Time now) {
	for (int attempt = 0; attempt < 8; ++attempt) {
		if (auto drop = std::exchange(dropPending, {})) {
			dropClient(drop->reason, drop->text, now);
		}
		if (std::exchange(virtualBroken, false)) {
			breakVirtual(now);
		}
		reconcile(now);
		bool active = watchingControllers();
		if (active != controllersActive) {
			controllersActive = active;
			if (active) {
				rescanControllers();
			} else {
				controllers.clear();
				controllerFailed.clear();
			}
		}
		syncWatch(now);
		if (!dropPending && !virtualBroken) {
			return;
		}
	}
}
void Core::clientSaid(Request req, Time now) {
	client->lastHeard = now;
	switch (req.kind) {
	case HELLO:
		dropLater(Goodbye::Malformed, "a second HELLO");
		break;
	case START:
		client->wants = true;
		break;
	case STOP:
		client->wants = false;
		if (capturing) {
			letGo(Released::Stopped, false, now);
		} else {
			sendClient(released(Released::Stopped));
		}
		break;
	case VERDICT:
		if (req.value == VERDICT_WAIT && !(client->features & FEATURE_WAIT)) {
			dropLater(Goodbye::Malformed, "WAIT without FEATURE_WAIT");
			break;
		}
		if (!req.seq || req.seq >= nextSeq) {
			dropLater(Goodbye::Malformed, "a verdict on a key which was never sent");
			break;
		}
		for (auto &e : line) {
			if (e.seq == req.seq && e.press && !e.verdict) {
				if (req.value == VERDICT_WAIT) {
					e.waited = true;
				} else {
					e.verdict = bool(req.value);
					if (auto t = recalled(req.seq); req.value && t) {
						t->kept = true;
					}
				}
				break;
			}
		}
		if (req.value != VERDICT_WAIT) {
			advance(now);
		}
		break;
	case HEARTBEAT:
		sendClient(echo(req.counter));
		break;
	case TYPE:
		typeKey(req, now);
		break;
	case LATE_PASS:
		latePass(req.seq, req.waiting);
		break;
	case POINTER_MOVE:
	case POINTER_BUTTON:
		sendClient(pointed(req.tag, point(req, now)));
		break;
	case SET_CONTROLLER:
		client->controllerMode = req.mode;
		client->deadzone = req.deadzone;
		break;
	}
}

Core::Told *Core::recalled(uint64_t seq) {
	if (told.empty()) {
		return nullptr;
	}
	auto offset = seq - told.front().key.seq;
	return offset < told.size() && told[offset].key.seq == seq ? &told[offset] : nullptr;
}
void Core::recall(Key key) {
	if (key.value == KEY_RELEASE && modifier(key.code)) {
		for (auto it = told.rbegin(); it != told.rend(); ++it) {
			if (it->key.value == KEY_PRESS && it->key.device == key.device && it->key.code == key.code &&
				!it->released) {
				it->released = key.seq;
				break;
			}
		}
	}
	told.push_back({key});
	if (told.size() > LATE_PASS_RECALL) {
		told.pop_front();
	}
}
// Only a previously kept physical modifier, held when the waiting press was
// made, can be passed retroactively. Each modifier may be named just once.
void Core::latePass(uint64_t kept, uint64_t waiting) {
	auto first = recalled(kept);
	auto second = recalled(waiting);
	if (!kept || !waiting || kept >= nextSeq || waiting >= nextSeq ||
		(first && (first->key.value != KEY_PRESS || first->key.code == KEY_CAPSLOCK ||
				   !modifier(first->key.code) || (first->key.flags & KEY_TYPED) || first->named)) ||
		(second && (second->key.value != KEY_PRESS || !(second->key.flags & KEY_ASK)))) {
		dropLater(Goodbye::Malformed, "invalid LATE_PASS");
		return;
	}
	if (!first) {
		return;
	}
	first->named = true;
	if (!second || !first->kept || kept >= waiting || (first->released && *first->released <= waiting)) {
		return;
	}
	if (std::ranges::any_of(line, [=](auto &e) { return e.seq == waiting && e.press && !e.verdict; })) {
		late.emplace_back(waiting, DeviceKey{first->key.device, first->key.code});
	}
}
void Core::putLate(uint64_t seq) {
	std::erase_if(late, [&](auto &item) {
		if (item.first != seq) {
			return false;
		}
		auto it = passed.find(item.second);
		if (it != passed.end() && !it->second) {
			it->second = true;
			pressVirtual(item.second.second);
		}
		return true;
	});
}
bool Core::Bucket::take(Time now) {
	auto each = std::chrono::duration_cast<Duration>(1s) / rate;
	auto earned = std::max(Duration::zero(), now - since) / each;
	if (earned >= burst - tokens) {
		tokens = burst;
		since = now;
	} else {
		tokens += earned;
		since += each * earned;
	}
	if (!tokens) {
		return false;
	}
	--tokens;
	return true;
}
bool Core::mayType() const {
	return capturing && !asleep && virt && !settling && client && client->wants &&
		   sessionInFront() == client->session;
}
bool Core::altOnVirtual() const {
	return pressed[KEY_LEFTALT] || pressed[KEY_RIGHTALT];
}
bool Core::sysrqRefuses(uint16_t code) const {
	bool hasAlt = altOnVirtual() || std::ranges::any_of(heldBack, [](auto key) { return alt(key.second); });
	return sysrqActive || (code == KEY_SYSRQ && hasAlt) || (alt(code) && pressed[KEY_SYSRQ]);
}
void Core::Pointer::settle(Time now) {
	if (settling) {
		switch (settling->check(*device, now)) {
		case Settling::Pending:
			return;
		case Settling::Failed:
			device.reset();
			break;
		case Settling::Ready:
			break;
		}
		settling.reset();
	}
}
bool Core::Pointer::write(std::initializer_list<InputEvent> events) {
	if (device->emitFrame(events)) {
		return true;
	}
	// A partial frame can leave a button down. Remove only the pointer and refuse future
	// requests on this connection. The keyboard and any pending verdicts remain intact.
	device.reset();
	down.reset();
	return false;
}
void Core::Pointer::release() {
	for (size_t i = 0; i < down.size(); ++i) {
		if (down[i] && !write({{EV_KEY, pointerButtons[i], 0}})) {
			break;
		}
	}
	down.reset();
}
uint8_t Core::point(Request req, Time now) {
	auto &p = client->pointer;
	if (!p.device) {
		return POINTED_LOST;
	}
	if (req.kind == POINTER_BUTTON && !req.value) {
		// A release must never wait for the rate limit or another keyboard verdict.
		auto index = req.button - POINTER_LEFT;
		if (!p.down[index]) {
			return POINTED_NOT_DOWN;
		}
		client->pointing.take(now);
		if (!p.write({{EV_KEY, pointerButtons[index], 0}})) {
			return POINTED_LOST;
		}
		p.down.reset(index);
		return POINTED_OUT;
	}
	if (!mayType() || p.settling) {
		return POINTED_REFUSED_STATE;
	}
	if (req.kind == POINTER_MOVE) {
		if (!client->pointing.take(now)) {
			return POINTED_REFUSED_FULL;
		}
		// The kernel filters unchanged axes. On a repeat (including an initial 0,0), force a
		// fresh absolute event so the user's physical mouse may have moved in the meantime.
		auto destination = std::pair{req.x, req.y};
		if (p.position == destination && !p.write({{EV_ABS, ABS_X, req.x ^ 1}})) {
			return POINTED_LOST;
		}
		if (!p.write({{EV_ABS, ABS_X, req.x}, {EV_ABS, ABS_Y, req.y}})) {
			return POINTED_LOST;
		}
		p.position = destination;
		return POINTED_OUT;
	}
	auto index = req.button - POINTER_LEFT;
	auto code = pointerButtons[index];
	if (p.down[index] || sysrqRefuses(code)) {
		return POINTED_REFUSED_BUTTON;
	}
	if (!client->pointing.take(now)) {
		return POINTED_REFUSED_FULL;
	}
	flushModifiers();
	if (virtualBroken || !p.write({{EV_KEY, code, 1}})) {
		return POINTED_LOST;
	}
	p.down.set(index);
	return POINTED_OUT;
}
void Core::typeKey(Request req, Time now) {
	bool press = req.value;
	auto code = req.code;
	uint8_t refused = 0;
	if (!mayType()) {
		refused = TYPED_REFUSED_STATE;
	} else if (!press) {
		if (!typedDown[code]) {
			refused = TYPED_NOT_DOWN;
		}
	} else if (!typeable(code) || typedDown[code] || sysrqRefuses(code)) {
		refused = TYPED_REFUSED_KEY;
	} else if (size_t(std::ranges::count_if(line, [](auto &e) { return e.tag.has_value(); })) >=
			   TYPED_WAITING_LIMIT) {
		refused = TYPED_REFUSED_FULL;
	}
	// Never prevent a release because the bucket ran dry.
	if (!refused && !client->typing.take(now) && press) {
		refused = TYPED_REFUSED_FULL;
	}
	if (refused) {
		sendClient(typed(req.tag, 0, refused));
		return;
	}
	typedDown[code] = press;
	Entry e{0, TYPED_DEVICE, code, press, now};
	e.tag = req.tag;
	if (req.mode == TYPE_DECIDE) {
		e.seq = nextSeq++;
		sendKey({e.seq, TYPED_DEVICE, code, req.value, uint8_t(KEY_TYPED | (press ? KEY_ASK : 0))});
	} else if (press) {
		e.verdict = false;
	}
	line.push_back(e);
	advance(now);
}
uint8_t Core::putTyped(const Entry &e, bool keep) {
	DeviceKey key{e.device, e.code};
	if (!e.press) {
		auto old = passed.extract(key);
		if (!old) {
			return TYPED_NOT_DOWN;
		}
		if (!old.mapped()) {
			return TYPED_KEPT;
		}
		return releaseVirtual(e.code) ? TYPED_OUT : TYPED_LOST;
	}
	if (keep) {
		passed[key] = false;
		return TYPED_KEPT;
	}
	if (virtualBroken) {
		return TYPED_LOST;
	}
	// Recheck at emission time. Earlier physical presses may have just been passed.
	if (!mayType()) {
		return TYPED_REFUSED_STATE;
	}
	if (sysrqRefuses(e.code)) {
		return TYPED_REFUSED_KEY;
	}
	auto before = pressed[e.code];
	pressVirtual(e.code);
	if (pressed[e.code] <= before) {
		return TYPED_LOST;
	}
	passed[key] = true;
	return TYPED_OUT;
}
void Core::loseTyped() {
	std::erase_if(line, [&](auto &e) {
		if (e.tag) {
			sendClient(typed(*e.tag, e.seq, TYPED_LOST));
		}
		return e.tag.has_value();
	});
	typedDown.reset();
}

bool Core::watchingControllers() const {
	return !asleep && client && client->controllerMode != CONTROLLER_OFF &&
		   sessionInFront() == client->session;
}
void Core::syncWatch(Time now) {
	bool wanted = capturing || watchingControllers();
	if (watching == wanted) {
		return;
	}
	watching = wanted;
	if (!devices.watch(wanted)) {
		log("could not update device hotplug watch");
	}
	if (!wanted) {
		rescanAt.reset();
	} else if (!rescanAt) {
		rescanAt = now + RESCAN_INTERVAL;
	}
}
void Core::watchReady(Time now) {
	if (devices.watchDrain()) {
		if (capturing) {
			rescan(now);
		}
		if (watchingControllers()) {
			rescanControllers();
		}
	}
	settle(now);
}
void Core::rescanControllers() {
	auto found = devices.scan(true);
	if (!found) {
		log("cannot list controllers");
		return;
	}
	std::set<uint32_t> present;
	for (auto &f : *found) {
		present.insert(f.number);
	}
	std::erase_if(controllers, [&](auto &p) { return !present.contains(p.first); });
	std::erase_if(controllerFailed, [&](auto n) { return !present.contains(n); });
	for (auto &f : *found) {
		if (controllers.contains(f.number)) {
			continue;
		}
		if (auto c = devices.openController(f)) {
			controllerFailed.erase(f.number);
			controllers.emplace(f.number, Ctrl{std::move(c)});
		} else if (controllerFailed.insert(f.number).second) {
			log("cannot open controller");
		}
	}
}
void Core::controllerReady(uint32_t n, Time now) {
	auto it = controllers.find(n);
	if (it == controllers.end()) {
		return;
	}
	auto &ctrl = it->second;
	Events events;
	bool ok = ctrl.device->read(events);
	if (watchingControllers()) {
		int zone = std::max<int>(5, client->deadzone);
		uint8_t kind = 0;
		for (auto [type, code, value] : events) {
			if (type == EV_KEY && controllerButton(code)) {
				if (value == 1 && !kind) {
					kind = CONTROLLER_KIND_BUTTON;
				}
			} else if (type == EV_ABS && controllerHat(code)) {
				int sign = (value > 0) - (value < 0);
				auto prev = std::exchange(ctrl.hats[code], sign);
				if (sign && prev != sign && !kind) {
					kind = CONTROLLER_KIND_BUTTON;
				}
			} else if (type == EV_ABS && controllerAxis(code)) {
				auto range = ctrl.device->axisRange(code);
				if (!range) {
					continue;
				}
				auto [lo, hi] = *range;
				int pct = deflection(value, lo, hi, unipolar(code, lo));
				if (pct > zone) {
					if (ctrl.axesActive.insert(code).second &&
						client->controllerMode == CONTROLLER_BUTTONS_AND_STICKS && !kind) {
						kind = CONTROLLER_KIND_AXIS;
					}
				} else if (pct <= releasePercent(zone)) {
					ctrl.axesActive.erase(code);
				}
			}
		}
		if (kind) {
			sendClient({CONTROLLER_INPUT, kind});
		}
	}
	if (!ok) {
		controllers.erase(n);
	}
	settle(now);
}
void Core::reconcile(Time now) {
	bool wanted = client && client->wants;
	if (!wanted || asleep || sessionInFront() != client->session) {
		if (settling && settling->probe) {
			settling->probe->spoiled = true;
		}
		if (capturing) {
			auto why = Released::Background;
			if (!wanted) {
				why = Released::Stopped;
			} else if (!asleep && front.state == Front::Unknown && !consoleMoved) {
				why = Released::SessionUnknown;
			}
			letGo(why, false, now);
		}
		return;
	}
	if (!virt) {
		virt = devices.createVirtual();
		if (!virt) {
			log("cannot create the virtual keyboard");
			virtualFailed();
			return;
		}
		log("made the virtual keyboard");
		settling = Settling{now, now};
		if (client->features & FEATURE_VIRTUAL_SEEN) {
			uint16_t all = 0;
			for (auto code : LEDS) {
				all |= 1u << code;
			}
			if (virt->setOwnLeds(all)) {
				settling->probe = Probe{client->conn};
			} else {
				virtualBroken = true;
			}
		}
		settleVirtual(now);
		return;
	}
	if (!settling && !capturing) {
		log("capturing");
		capturing = true;
		tellVirtual(VIRTUAL_OLD);
		tellLocks();
		syncWatch(now);
		rescan(now);
	}
}
Time Core::Settling::nextWake() const {
	return appeared ? *appeared + VIRTUAL_SETTLE : std::min(look, made + VIRTUAL_APPEAR_TIMEOUT);
}
void Core::Settling::thaw(Time now) {
	made = std::max(made, now);
	look = std::max(look, now);
	if (appeared) {
		appeared = std::max(*appeared, now);
	}
}
Core::Settling::Status Core::Settling::check(VirtualOutput &device, Time now) {
	bool overdue = now >= made + VIRTUAL_APPEAR_TIMEOUT;
	if (!appeared && (now >= look || overdue)) {
		auto result = device.appeared();
		if (result && *result) {
			appeared = now;
		} else if (result && !overdue) {
			look = now + KEYS_UP_RETRY;
		} else {
			return Failed;
		}
	}
	return appeared && now >= *appeared + VIRTUAL_SETTLE ? Ready : Pending;
}
void Core::settleVirtual(Time now) {
	if (!settling) {
		return;
	}
	auto &s = *settling;
	auto status = s.check(*virt, now);
	if (status == Settling::Failed) {
		log("the virtual keyboard did not appear");
		virt.reset();
		settling.reset();
		virtualFailed();
		return;
	}
	if (status == Settling::Ready) {
		log("the virtual keyboard is ready");
		if (s.probe) {
			readLights(now);
			auto &p = *s.probe;
			if (p.written) {
				if (p.written->leds) {
					setLeds(p.written->leds, p.written->by);
				}
			} else if (!virt->setOwnLeds(0)) {
				virtualBroken = true;
			}
			if (client && client->conn == p.conn && client->wants && sessionInFront() == client->session &&
				!p.spoiled && !virtualBroken) {
				tellVirtual(p.written ? VIRTUAL_SEEN : VIRTUAL_UNSEEN);
			}
		}
		settling.reset();
	}
}
void Core::readLights(Time now) {
	std::optional<uint16_t> change;
	if (!virt->readLeds(change)) {
		virtualBroken = true;
		return;
	}
	if (!change) {
		return;
	}
	if (settling && settling->probe) {
		// Compose is part of the probe. Only count a server writing its own state over it.
		if (!(*change & (1u << LED_COMPOSE))) {
			auto &w = settling->probe->written;
			w = Written{w ? w->first : now, *change, sessionInFront()};
		}
	} else {
		setLeds(*change, sessionInFront());
	}
}
void Core::virtualReady(Time now) {
	if (!virt) {
		return;
	}
	readLights(now);
	settle(now);
}
void Core::tellVirtual(uint8_t status) {
	if (client && (client->features & FEATURE_VIRTUAL_SEEN) && !client->virtualTold) {
		client->virtualTold = true;
		sendClient({VIRTUAL, status});
	}
}
void Core::virtualFailed() {
	if (client && client->wants) {
		client->wants = false;
		sendClient(released(Released::VirtualKeyboard));
	}
}
void Core::breakVirtual(Time now) {
	log("virtual keyboard failed, destroying it");
	virt.reset();
	settling.reset();
	pressed.fill(0);
	sysrqActive = false;
	if (capturing) {
		letGo(Released::VirtualKeyboard, false, now);
		if (client) {
			client->wants = false;
		}
	} else {
		virtualFailed();
	}
}

void Core::rescan(Time now) {
	rescanAt = now + RESCAN_INTERVAL;
	auto found = devices.scan(false);
	if (!found) {
		log("cannot list keyboards");
		return;
	}
	std::set<uint32_t> present;
	for (auto &f : *found) {
		present.insert(f.number);
	}
	std::erase_if(known, [&](auto n) { return !present.contains(n) && !keyboards.contains(n); });
	std::erase_if(openFailed, [&](auto n) { return !present.contains(n); });
	for (auto &f : *found) {
		auto n = f.number;
		if (known.contains(n)) {
			continue;
		}
		if (f.assessment.keyboard) {
			if (auto k = devices.open(f)) {
				known.insert(n);
				openFailed.erase(n);
				keyboards.emplace(n, Kbd{std::move(k), f.name});
				tryGrab(n, now);
			} else if (openFailed.insert(n).second) {
				log("cannot open keyboard");
			}
		} else if (f.assessment.ignored) {
			known.insert(n);
			log("leaving alone " + std::to_string(n) + " (" + printable(f.name) + ")");
			sendClient(deviceStatus(n, DeviceStatus::Ignored, uint8_t(*f.assessment.ignored), f.name));
		}
	}
}
void Core::tryGrab(uint32_t n, Time now) {
	auto it = keyboards.find(n);
	if (it == keyboards.end()) {
		return;
	}
	auto &k = it->second;
	auto set = [&](DeviceStatus status, Time retry) {
		k.state = status;
		k.retry = retry;
		if (k.reported != status) {
			k.reported = status;
			log("keyboard " + std::to_string(n) + " (" + printable(k.name) + "): " +
				(status == DeviceStatus::Held	   ? "Held"
				 : status == DeviceStatus::Waiting ? "Waiting"
												   : "Busy"));
			sendClient(deviceStatus(n, status, 0, k.name));
		}
	};
	auto &d = *k.device;
	auto down = d.keysDown();
	if (!down) {
		return vanish(n, now);
	}
	if (down->any()) {
		return set(DeviceStatus::Waiting, now + KEYS_UP_RETRY);
	}
	// Drain all pre-grab events. Check again after grabbing to close the race
	// with a press between the first query and EVIOCGRAB.
	Events stale;
	d.read(stale);
	switch (d.grab()) {
	case Grab::Gone:
		return vanish(n, now);
	case Grab::Error:
	case Grab::Busy:
		return set(DeviceStatus::Busy, now + BUSY_RETRY);
	case Grab::Held:
		break;
	}
	down = d.keysDown();
	if (!down) {
		d.ungrab();
		return vanish(n, now);
	}
	if (down->any()) {
		if (!d.ungrab()) {
			keyboards.erase(n);
			known.erase(n);
			rescanAt = now;
			return;
		}
		d.read(stale);
		return set(DeviceStatus::Waiting, now + KEYS_UP_RETRY);
	}
	set(DeviceStatus::Held, {});
	if (leds) {
		if (!d.setLeds(*leds)) {
			log("cannot show the lock lights");
		}
	} else if (auto initial = d.leds()) {
		leds = initial;
		ledsBy = sessionInFront();
		tellLocks();
	}
}
void Core::setLeds(uint16_t value, std::optional<std::string> by) {
	if (leds == value && ledsBy == by) {
		return;
	}
	leds = value;
	ledsBy = std::move(by);
	for (auto &[n, k] : keyboards) {
		if (k.state == DeviceStatus::Held && !k.device->setLeds(value)) {
			log("cannot show the lock lights");
		}
	}
	tellLocks();
}
void Core::tellLocks() {
	if (client && leds && ledsBy == client->session && sessionInFront() == client->session) {
		sendClient(locks(*leds));
	}
}
void Core::vanish(uint32_t n, Time now) {
	auto node = keyboards.extract(n);
	if (!node) {
		return;
	}
	auto &k = node.mapped();
	known.erase(n);
	enterFrame(n, std::move(k.frame), now);
	for (uint16_t c = 0; c < KEY_CNT; ++c) {
		if (k.down[c]) {
			enter(n, c, KEY_RELEASE, KEY_SYNTHETIC, now);
		}
	}
	enterFrame(n, releases(k.buttons), now);
	k.device.reset();
	sendClient(deviceStatus(n, DeviceStatus::Gone, 0, k.name));
	advance(now);
}
void Core::keyboardReady(uint32_t n, Time now) {
	auto it = keyboards.find(n);
	if (it == keyboards.end()) {
		return;
	}
	Events events;
	bool ok = it->second.device->read(events);
	if (it->second.state == DeviceStatus::Held) {
		batch.assign(events.begin(), events.end());
		batchFrom = n;
		while (capturing && keyboards.contains(n) && !keyboards.at(n).resyncDue && !batch.empty()) {
			auto ev = batch.front();
			batch.pop_front();
			event(n, ev, now);
		}
		batch.clear();
		if (keyboards.contains(n) && std::exchange(keyboards.at(n).resyncDue, false)) {
			resync(n, now);
		}
	} else if (ok && it->second.state == DeviceStatus::Waiting) {
		tryGrab(n, now);
	}
	if (!ok) {
		vanish(n, now);
	}
	advance(now);
	settle(now);
}
void Core::event(uint32_t n, InputEvent ev, Time now) {
	auto &k = keyboards.at(n);
	auto [kind, code, value] = ev;
	if (kind == EV_SYN && code == SYN_DROPPED) {
		k.resyncDue = true;
	} else if (kind == EV_SYN && code == SYN_REPORT) {
		enterFrame(n, std::exchange(k.frame, {}), now);
	} else if (isConsumerControl(kind, code)) {
		if (kind == EV_KEY) {
			if (value == 1 && !k.buttons[code]) {
				k.buttons.set(code);
			} else if (value == 0 && k.buttons[code]) {
				k.buttons.reset(code);
			} else {
				return;
			}
		}
		k.frame.push_back(ev);
	} else if (kind == EV_KEY && isVirtualKey(code)) {
		if (k.unseen[code]) {
			if (value != KEY_REPEAT) {
				k.unseen.reset(code);
			}
			if (value != KEY_PRESS) {
				return;
			}
		}
		if (value == KEY_PRESS && !k.down[code]) {
			k.down.set(code);
			if (chordHeld()) {
				k.down.reset(code);
				return emergency(now);
			}
			enter(n, code, KEY_PRESS, KEY_ASK, now);
		} else if (value == KEY_RELEASE && k.down[code]) {
			k.down.reset(code);
			enter(n, code, KEY_RELEASE, 0, now);
		} else if (value == KEY_REPEAT && k.down[code]) {
			enter(n, code, KEY_REPEAT, 0, now);
		}
	}
}
void Core::enterFrame(uint32_t n, Events events, Time now) {
	if (events.empty()) {
		return;
	}
	Entry entry{0, n, 0, false, now};
	entry.frame = nextFrame++;
	frames.emplace(*entry.frame, std::move(events));
	line.push_back(entry);
}
// Reconstruct only releases and modifiers after a kernel queue overrun. Missed
// ordinary presses count for the emergency chord, but must never become text.
void Core::resync(uint32_t n, Time now) {
	auto &k = keyboards.at(n);
	auto down = k.device->keysDown();
	if (!down) {
		return vanish(n, now);
	}
	bool numLock = leds && (*leds & (1u << LED_NUML));
	KeySet found;
	k.unseen.reset();
	for (uint16_t c = 0; c < KEY_CNT; ++c) {
		if ((*down)[c] && !k.down[c] && isVirtualKey(c)) {
			if (modifies(c) && !(c == KEY_KP0 && numLock)) {
				found.set(c);
			} else {
				k.unseen.set(c);
			}
		}
	}
	enterFrame(n, std::exchange(k.frame, {}), now);
	for (uint16_t c = 0; c < KEY_CNT; ++c) {
		if (k.down[c] && !(*down)[c]) {
			k.down.reset(c);
			enter(n, c, KEY_RELEASE, KEY_SYNTHETIC, now);
		}
	}
	enterFrame(n, releases(k.buttons & ~*down), now);
	k.buttons &= *down;
	for (uint16_t c = 0; c < KEY_CNT; ++c) {
		if (found[c]) {
			k.down.set(c);
			enter(n, c, KEY_PRESS, KEY_ASK | KEY_SYNTHETIC, now);
		}
	}
	if (chordHeld()) {
		emergency(now);
	}
}
bool Core::chordHeld() const {
	auto held = [&](uint16_t code) {
		return std::ranges::any_of(keyboards, [=](auto &entry) {
			auto &k = entry.second;
			return k.state == DeviceStatus::Held && (k.down[code] || k.unseen[code]);
		});
	};
	return held(KEY_BACKSPACE) && held(KEY_ESC) && (held(KEY_ENTER) || held(KEY_KPENTER));
}
void Core::emergency(Time now) {
	if (client) {
		client->wants = false;
	}
	letGo(Released::Emergency, true, now);
	log("the emergency chord: let go of every keyboard");
}
void Core::enter(uint32_t n, uint16_t code, uint8_t value, uint8_t flags, Time now) {
	auto seq = nextSeq++;
	if (value != KEY_REPEAT) {
		Entry e{seq, n, code, value == KEY_PRESS, now};
		e.madeUp = e.press && (flags & KEY_SYNTHETIC);
		line.push_back(e);
	}
	sendKey({seq, n, code, value, flags});
}
void Core::advance(Time now) {
	bool giveUp = false;
	while (!line.empty()) {
		auto e = line.front();
		if (e.frame) {
			line.pop_front();
			auto f = frames.extract(*e.frame);
			if (f) {
				putFrame(f.mapped());
			}
			continue;
		}
		if (e.tag && (!e.press || !e.seq)) {
			line.pop_front();
			sendClient(typed(*e.tag, e.seq, putTyped(e, false)));
			continue;
		}
		DeviceKey key{e.device, e.code};
		if (e.press) {
			bool keep = false;
			if (e.verdict) {
				unanswered.reset();
				keep = *e.verdict;
			} else if (now >= e.bound()) {
				Time first = unanswered && e.arrival <= unanswered->second + UNANSWERED_GAP
								 ? unanswered->first
								 : e.arrival;
				unanswered.emplace(first, e.arrival);
				sendClient(expired(e.seq));
				if (e.bound() >= first + UNANSWERED_SPAN) {
					giveUp = true;
				}
			} else {
				break;
			}
			line.pop_front();
			if (!late.empty()) {
				putLate(e.seq);
			}
			if (e.tag) {
				sendClient(typed(*e.tag, e.seq, putTyped(e, keep)));
				continue;
			}
			bool pass = !keep && !(e.madeUp && (e.code == KEY_INSERT || e.code == KEY_KP0));
			passed[key] = pass;
			if (pass && e.madeUp && e.code != KEY_CAPSLOCK) {
				heldBack.push_back(key);
			} else if (pass) {
				pressVirtual(e.code);
			}
		} else {
			line.pop_front();
			auto old = passed.extract(key);
			if (old && old.mapped() && !std::erase(heldBack, key)) {
				releaseVirtual(e.code);
			}
		}
	}
	releaseEarly();
	if (giveUp) {
		dropLater(Goodbye::Unanswered, "presses went unanswered for 1000 ms");
	}
}
// Release a nonmodifier ahead of a stalled verdict only if its own matching
// press has passed. Never change the modifiers an earlier press will see.
void Core::releaseEarly() {
	std::set<DeviceKey> waiting;
	for (auto it = line.begin(); it != line.end();) {
		auto &e = *it;
		DeviceKey key{e.device, e.code};
		if (e.frame) {
			auto &events = frames.at(*e.frame);
			if (std::ranges::all_of(events, [&](auto &b) {
					return b.kind == EV_KEY && b.value == 0 && !waiting.contains({e.device, b.code});
				})) {
				putFrame(events);
				frames.erase(*e.frame);
				it = line.erase(it);
				continue;
			}
			for (auto &b : events) {
				if (b.kind == EV_KEY && b.value == 1) {
					waiting.emplace(e.device, b.code);
				}
			}
		} else if (e.press) {
			waiting.insert(key);
		} else if (!waiting.contains(key) && !modifier(e.code) && passed.contains(key) && passed.at(key)) {
			passed.erase(key);
			bool ok = releaseVirtual(e.code);
			if (e.tag) {
				sendClient(typed(*e.tag, e.seq, ok ? TYPED_OUT : TYPED_LOST));
			}
			it = line.erase(it);
			continue;
		}
		++it;
	}
}
void Core::flushModifiers() {
	for (auto key : heldBack) {
		putDown(key.second);
	}
	heldBack.clear();
}
void Core::pressVirtual(uint16_t code) {
	flushModifiers();
	putDown(code);
}
void Core::putDown(uint16_t code) {
	if (!virt || settling) {
		return;
	}
	auto &held = pressed[code];
	if (!held && !virt->emit(code, 1)) {
		virtualBroken = true;
		return;
	}
	if (++held == 1 && code == KEY_SYSRQ && altOnVirtual()) {
		sysrqActive = true;
	}
}
bool Core::releaseVirtual(uint16_t code) {
	auto &held = pressed[code];
	if (!held || --held) {
		return true;
	}
	if (virt && !settling && !virt->emit(code, 0)) {
		virtualBroken = true;
		return false;
	}
	if (alt(code) && !altOnVirtual()) {
		sysrqActive = false;
	}
	return true;
}
void Core::putFrame(const Events &events) {
	if (!virt || settling) {
		return;
	}
	if (std::ranges::any_of(events, [](auto &e) { return e.kind != EV_KEY || e.value == 1; })) {
		flushModifiers();
	}
	Events frame;
	for (auto e : events) {
		if (e.kind != EV_KEY) {
			frame.push_back(e);
		} else {
			auto &held = pressed[e.code];
			if (e.value == 1 && ++held == 1) {
				frame.push_back(e);
			}
			if (e.value == 0 && held && !--held) {
				frame.push_back(e);
			}
		}
	}
	if (!frame.empty() && !virt->emitFrame(frame)) {
		virtualBroken = true;
	}
}

void Core::letGo(std::optional<Released> why, bool dropUndecided, Time now) {
	if (client) {
		client->pointer.release();
	}
	late.clear();
	for (auto &t : told) {
		t.kept = false;
	}
	loseTyped();
	if (dropUndecided) {
		auto first = std::ranges::find_if(line, [](auto &e) { return e.press && !e.verdict; });
		line.erase(first, line.end());
	} else {
		for (auto &e : line) {
			if (e.press && !e.verdict) {
				e.verdict = false;
			}
		}
	}
	advance(now);
	frames.clear();
	for (uint16_t c = 0; c < KEY_CNT; ++c) {
		if (pressed[c]) {
			pressed[c] = 0;
			if (virt && !settling && !virt->emit(c, 0)) {
				virtualBroken = true;
			}
		}
	}
	sysrqActive = false;
	passed.clear();
	heldBack.clear();
	// Drain the unread part of this batch and the last events queued while
	// grabbed. Never tell a background client about newly arrived presses.
	if (!batch.empty()) {
		Events rest(batch.begin(), batch.end());
		batch.clear();
		auto it = keyboards.find(batchFrom);
		if (it != keyboards.end()) {
			tap(batchFrom, it->second.down, it->second.frame, rest);
		} else {
			KeySet down;
			Events frame;
			tap(batchFrom, down, frame, rest);
			tapFrame(frame);
		}
	}
	for (auto &[n, k] : keyboards) {
		Events events;
		if (k.state == DeviceStatus::Held) {
			k.device->read(events);
		}
		tap(n, k.down, k.frame, events);
		tapFrame(k.frame);
		k.device->ungrab();
	}
	keyboards.clear();
	known.clear();
	openFailed.clear();
	capturing = false;
	syncWatch(now);
	unanswered.reset();
	constexpr const char *names[] = {"the client went", "Stopped",		   "Emergency",
									 "Background",		"VirtualKeyboard", "SessionUnknown"};
	log(std::string("let go of every keyboard: ") + names[why ? size_t(*why) : 0]);
	if (why) {
		sendClient(released(*why));
	}
}
void Core::tap(uint32_t n, KeySet &down, Events &frame, const Events &events) {
	bool tell = client && sessionInFront() == client->session;
	for (auto e : events) {
		if (e.kind == EV_SYN && e.code == SYN_DROPPED) {
			return;
		}
		if (e.kind == EV_SYN && e.code == SYN_REPORT) {
			tapFrame(frame);
			continue;
		}
		if (isConsumerControl(e.kind, e.code)) {
			frame.push_back(e);
			continue;
		}
		if (e.kind != EV_KEY || !isVirtualKey(e.code) || e.value == KEY_REPEAT) {
			continue;
		}
		if (down[e.code]) {
			down.reset(e.code);
			if (tell) {
				sendKey({nextSeq++, n, e.code, KEY_RELEASE, 0});
			}
		}
		if (e.value == KEY_PRESS) {
			pressVirtual(e.code);
			bool emitted = pressed[e.code] > 0;
			releaseVirtual(e.code);
			if (tell && emitted) {
				sendKey({nextSeq++, n, e.code, KEY_PRESS, 0});
				sendKey({nextSeq++, n, e.code, KEY_RELEASE, 0});
			}
		}
	}
}
void Core::tapFrame(Events &frame) {
	std::erase_if(frame, [](auto e) { return e.kind == EV_KEY && e.value != 1; });
	Events lifted;
	for (auto e : frame) {
		if (e.kind == EV_KEY) {
			lifted.push_back({EV_KEY, e.code, 0});
		}
	}
	putFrame(frame);
	putFrame(lifted);
	frame.clear();
}
} // namespace keyd
