#pragma once
#include "device.hpp"
#include <bitset>
#include <deque>
#include <initializer_list>
#include <map>
#include <set>
#include <variant>

namespace keyd {
using ConnId = uint64_t;
struct Peer {
	uint32_t pid, uid, gid;
};
struct Front {
	enum State { Unknown, Nobody, Session };
	State state = Unknown;
	std::string id{};
	uint32_t uid = 0, vt = 0;
	bool operator==(const Front &) const = default;
};
struct Refusal {
	Goodbye reason;
	std::string text;
};
using Admission = std::variant<std::string, Refusal>;
struct Output {
	enum Action { Send, Close, Admit };
	Action action;
	ConnId conn;
	Packet packet{};
	Peer peer{};
};
struct Source {
	enum Kind { Watch, Virtual, Keyboard, Controller };
	Kind kind;
	int fd;
	uint32_t number = 0;
};

// All state changes are serialized by the poll thread. Device I/O is nonblocking.
// Authentication, logind and watchdog work never run on this thread.
class Core {
  public:
	explicit Core(Devices &devices) : devices(devices) {}
	std::vector<Output> takeOutput() { return std::exchange(out, {}); }
	bool holding() const;
	std::optional<Time> oldestUndecided() const;
	std::vector<Source> pollSet() const;
	std::optional<Time> nextWake() const;
	void connected(ConnId conn, Peer peer, Time now);
	void received(ConnId conn, Bytes data, Time now);
	void disconnected(ConnId conn, Time now);
	void admitted(ConnId conn, Admission result, Time now);
	void frontChanged(Front front, Time now);
	void sleeping(bool asleep, Time now);
	bool thawed(Time now);
	void consoleChanged(uint32_t n, Time now);
	void keyboardReady(uint32_t n, Time now);
	void virtualReady(Time now);
	void watchReady(Time now);
	void controllerReady(uint32_t n, Time now);
	void tick(Time now);

  private:
	struct Written {
		Time first;
		uint16_t leds;
		std::optional<std::string> by;
	};
	struct Probe {
		ConnId conn;
		std::optional<Written> written{};
		bool spoiled = false;
	};
	struct Settling {
		Time made, look;
		std::optional<Time> appeared{};
		std::optional<Probe> probe{};
		enum Status { Pending, Ready, Failed };
		Status check(VirtualOutput &device, Time now);
		Time nextWake() const;
		void thaw(Time now);
	};
	struct Kbd {
		std::unique_ptr<Keyboard> device;
		std::string name;
		DeviceStatus state = DeviceStatus::Waiting;
		Time retry{};
		std::optional<DeviceStatus> reported{};
		KeySet down{}, unseen{}, buttons{};
		bool resyncDue = false;
		Events frame{};
	};
	struct Ctrl {
		std::unique_ptr<Controller> device;
		std::map<uint16_t, int> hats{};
		std::set<uint16_t> axesActive{};
	};
	struct Entry {
		uint64_t seq;
		uint32_t device;
		uint16_t code;
		bool press;
		Time arrival;
		std::optional<bool> verdict{};
		bool waited = false, madeUp = false;
		std::optional<uint32_t> tag{};
		std::optional<uint64_t> frame{};
		Time bound() const { return arrival + (waited ? VERDICT_WAIT_TIMEOUT : VERDICT_TIMEOUT); }
	};
	struct Told {
		Key key;
		bool kept = false, named = false;
		std::optional<uint64_t> released{};
	};
	struct Bucket {
		Time since;
		uint32_t rate, burst, tokens = burst;
		bool take(Time now);
	};
	struct Pointer {
		std::unique_ptr<VirtualOutput> device;
		std::optional<Settling> settling;
		std::pair<uint16_t, uint16_t> position{};
		std::bitset<3> down{};
		void settle(Time now);
		bool write(std::initializer_list<InputEvent> events);
		void release();
	};
	struct Client {
		ConnId conn;
		Peer peer;
		std::string session;
		uint32_t features;
		Time lastHeard;
		Bucket typing{lastHeard, TYPED_PER_SECOND, TYPED_BURST};
		Bucket pointing{lastHeard, POINTER_PER_SECOND, POINTER_BURST};
		Pointer pointer{};
		bool wants = false, virtualTold = false;
		uint8_t controllerMode = CONTROLLER_OFF, deadzone = 25;
	};
	struct Caller {
		Peer peer;
		Time since;
		std::optional<Time> admitting{};
		uint32_t features = 0;
		bool asked = false;
	};
	struct Refusals {
		Time since;
		size_t logged = 0, unlogged = 0;
	};
	using DeviceKey = std::pair<uint32_t, uint16_t>;
	Devices &devices;
	std::unique_ptr<VirtualKeyboard> virt;
	std::optional<Settling> settling;
	std::map<uint32_t, Kbd> keyboards;
	std::map<uint32_t, Ctrl> controllers;
	std::set<uint32_t> controllerFailed, known, openFailed;
	bool controllersActive = false, watching = false, capturing = false;
	std::optional<Time> rescanAt;

	// One ordered line across all devices, including injected keys and consumer control frames.
	std::deque<Entry> line;
	std::map<uint64_t, Events> frames;
	uint64_t nextFrame = 0, nextSeq = 1;
	std::map<DeviceKey, bool> passed;
	std::vector<DeviceKey> heldBack;
	std::deque<Told> told;
	std::vector<std::pair<uint64_t, DeviceKey>> late;
	std::array<uint16_t, KEY_CNT> pressed{};
	KeySet typedDown;
	bool sysrqActive = false;
	std::optional<uint16_t> leds;
	std::optional<std::string> ledsBy;
	std::optional<Client> client;
	std::map<ConnId, Caller> callers;
	std::set<ConnId> asking;
	Front front;
	std::optional<uint32_t> console;
	bool consoleMoved = false;
	std::optional<std::pair<std::string, uint32_t>> foundOn;
	std::optional<std::pair<Time, Time>> unanswered;
	std::optional<Refusal> dropPending;
	bool virtualBroken = false, asleep = false;
	std::optional<Time> woke, forgiven;
	std::optional<Refusals> refusals;
	std::deque<InputEvent> batch;
	uint32_t batchFrom = 0;
	std::vector<Output> out;
	std::string_view notInFront(uint32_t uid) const;
	void askWaiting();
	std::optional<std::string> sessionInFront() const;
	bool clientInFront() const;
	void sendClient(Packet p);
	void sendKey(Key key);
	void endRefusalSpan(Time now);
	void refuse(ConnId conn, Goodbye reason, std::string_view text, Time now);
	void dropLater(Goodbye reason, std::string_view text);
	void dropClient(Goodbye reason, std::string_view text, Time now);
	void settle(Time now);
	void clientSaid(Request req, Time now);
	Told *recalled(uint64_t seq);
	void recall(Key key);
	void latePass(uint64_t kept, uint64_t waiting);
	void putLate(uint64_t seq);
	bool mayType() const;
	bool altOnVirtual() const;
	bool sysrqRefuses(uint16_t code) const;
	uint8_t point(Request req, Time now);
	void typeKey(Request req, Time now);
	uint8_t putTyped(const Entry &e, bool keep);
	void loseTyped();
	bool watchingControllers() const;
	void syncWatch(Time now);
	void rescanControllers();
	void reconcile(Time now);
	void settleVirtual(Time now);
	void readLights(Time now);
	void tellVirtual(uint8_t status);
	void virtualFailed();
	void breakVirtual(Time now);
	void rescan(Time now);
	void tryGrab(uint32_t n, Time now);
	void setLeds(uint16_t value, std::optional<std::string> by);
	void tellLocks();
	void vanish(uint32_t n, Time now);
	void event(uint32_t n, InputEvent ev, Time now);
	void enterFrame(uint32_t n, Events events, Time now);
	void resync(uint32_t n, Time now);
	bool chordHeld() const;
	void emergency(Time now);
	void enter(uint32_t n, uint16_t code, uint8_t value, uint8_t flags, Time now);
	void advance(Time now);
	void releaseEarly();
	void flushModifiers();
	void pressVirtual(uint16_t code);
	void putDown(uint16_t code);
	bool releaseVirtual(uint16_t code);
	void putFrame(const Events &events);
	void letGo(std::optional<Released> why, bool dropUndecided, Time now);
	void tap(uint32_t n, KeySet &down, Events &frame, const Events &events);
	void tapFrame(Events &frame);
};
} // namespace keyd
