#include "check.hpp"
#include "../fetch.hpp"
#include "../local.hpp"
#include <thread>
#include <sys/socket.h>
#include <fcntl.h>

namespace checks {
namespace {
Variant parse(const std::string& value) {
	GError* error = nullptr;
	auto* body = g_variant_parse(nullptr, value.c_str(), nullptr, nullptr, &error);
	if (!body) {
		detail::GErrorPtr issue(error, g_error_free);
		throw std::runtime_error(error->message);
	}
	return Variant(body, g_variant_unref);
}

void decodeFields() {
	CHECK(stateFromName("busy") == STATE_BUSY);
	CHECK(stateFromName("defunct") == STATE_DEFUNCT);
	CHECK(stateFromName("manages-descendants") == STATE_MANAGES_DESCENDANTS);
	CHECK(stateFromName("read-only") == 43 && stateFromName("default") == 39);
	CHECK(!stateFromName("bogus") && stateName(64) == "unknown");
	States bits{};
	for (auto bit : {12, 43, 64})
		setState(bits, bit, true);
	CHECK(bits == States{1 << 12, 1 << 11});
	setState(bits, 12, false);
	CHECK(hasState(bits, 43) && !hasState(bits, 12) && !hasState(bits, 64));
	CHECK(interfaceBits({IFACE_TEXT, "other"}) == INTERFACE_TEXT_BIT);
	CHECK(decode::interfaces(parse("(['org.a11y.atspi.Text'],)").get()) == INTERFACE_TEXT_BIT);
	CHECK(decode::states(parse("([uint32 8],)").get()) == States{8, 0});
	CHECK(decode::states(parse("(@au [],)").get()) == States{});
	CHECK(decode::states(parse("([uint32 3, 5, 6],)").get()) == States{3, 5});
	CHECK(decode::role(parse("(uint32 95,)").get()) == ROLE_DOCUMENT_WEB);
	CHECK(decode::string(parse("('text ￼',)").get()) == "text ￼");
	CHECK(decode::attributes(parse("({'tag':'h2','level':'2'},)").get()) ==
		  Attributes{{"level", "2"}, {"tag", "h2"}});
	auto kids = decode::children(
		parse("([(':1.7',objectpath '/a'),(':1.7',objectpath '/org/a11y/atspi/null')],)").get());
	CHECK(kids.size() == 2 && kids[1].isNull());
	CHECK(decode::stringProperty(parse("(<<'Heading 1'>>,)").get()) == "Heading 1");
	CHECK(decode::refProperty(parse("(<(':1.7',objectpath '/a')>,)").get()) == kids.front());
	fails(FailureKind::Undecodable, [] { decode::stringProperty(parse("(<3>,)").get()); });
	fails(FailureKind::Undecodable, [] { decode::objRef(parse("(('bus','string'),)").get()); });
	fails(FailureKind::Undecodable, [] { decode::role(nullptr); });

	std::string item = "((':1.7',objectpath '/o'),(':1.7',objectpath '/root'),(':1.7',objectpath '/p'),"
					   "2,3,['org.a11y.atspi.Text'],'new',uint32 73,'desc',[uint32 2,1])";
	auto values = decode::items(parse("([" + item + "],)").get());
	CHECK(values.size() == 1 && values[0].name == "new" && values[0].object.path == "/o");
	CHECK(values[0].indexInParent == 2 && values[0].childCount == 3 && values[0].states == States{2, 1});
	CHECK(values[0].description == "desc" && values[0].interfaces == INTERFACE_TEXT_BIT);
	CHECK(decode::addAccessible(parse("(" + item + ",)").get()) == values[0]);
	CHECK(decode::removeAccessible(parse("((':1.7',objectpath '/o'),)").get()) == values[0].object);

	auto entries =
		decode::tree(parse("([((':1.7',objectpath '/o'), {'Name':<'Para'>,'ChildCount':<uint32 7>,"
						   "'Parent':<(':1.7',objectpath '/root')>, 'Attributes':<{'tag':'p','a':'1'}>}),"
						   "((':1.7',objectpath '/p'),{'ChildCount':<int64 1099511627776>,"
						   "'Attributes':<{'tag':<'p'>,'level':<2>}>})],)")
				.get());
	CHECK(entries.size() == 2 && entries[0].name == "Para" && !entries[0].description);
	CHECK(entries[0].parent->path == "/root" && entries[0].childCount == 7);
	CHECK(entries[0].attributes == Attributes{{"a", "1"}, {"tag", "p"}});
	CHECK(!entries[1].attributes && !entries[1].childCount);
	auto args = fetch::getTreeArguments({"Name"});
	CHECK(std::string_view(g_variant_get_type_string(args.get())) == "((aiia{ss}iaiiasib)as)");
}

void events() {
	auto event = [](std::string value) {
		return decode::event(APP, "/o", "org.a11y.atspi.Event.Object", "ChildrenChanged", parse(value).get())
			.value();
	};
	for (std::string tail : {"@a{sv} {}", "(':1.7',objectpath '/root')"}) {
		auto e = event("('add/system',4,0,<(':1.7',objectpath '/a')>," + tail + ")");
		CHECK(e.eventClass == "Object" && e.member == "ChildrenChanged" && e.minor == "add:system");
		CHECK(e.minorKind() == "add" && e.sender == APP && e.path == "/o" && e.detail1 == 4);
		CHECK(std::get<decode::ObjRef>(e.any).path == "/a");
	}
	CHECK(std::get<int64_t>(event("('role',0,0,<uint32 88>,@a{sv} {})").any) == 88);
	CHECK(std::get<int64_t>(event("('focused',1,0,<0>,@a{sv} {})").any) == 0);
	CHECK(std::get<std::string>(event("('insert',0,2,<'hi'>,@a{sv} {})").any) == "hi");
	CHECK(!decode::event(APP, "/o", "org.example.Other", "Thing", nullptr));
	fails(FailureKind::Undecodable, [&] { event("('bad',)"); });
}

void x11Protocol() {
	using namespace detail;
	using namespace detail::x11;
	CHECK(parseDisplay(":0") == Display{0, 0});
	CHECK(parseDisplay("unix:17.2") == Display{17, 2});
	for (auto bad : {"", ":", ":1.", "remote:1", ":1.2.3", ":-1", ":4294967296"})
		CHECK(!parseDisplay(bad));
	auto entry = [](std::string host, std::string number, std::string data) {
		std::string result("\1\0", 2);
		for (const auto& value : {host, number, std::string("MIT-MAGIC-COOKIE-1"), data}) {
			result += '\0';
			result += static_cast<char>(value.size());
			result += value;
		}
		return result;
	};
	auto file =
		entry("other", "0", "wrong") + entry("host", "2", "wrong") + entry("host", "0", "secret-cookie-16");
	CHECK(cookie(file, "host", 0) == "secret-cookie-16");
	file.pop_back();
	CHECK(!cookie(file, "host", 0));

	// A mock server selects screen 1 and intersperses ordinary and generic
	// events before replying to InternAtom.
	for (bool refuse : {false, true}) {
		int sockets[2];
		CHECK(socketpair(AF_UNIX, SOCK_STREAM, 0, sockets) == 0);
		auto client = own(g_socket_new_from_fd(sockets[0], nullptr));
		auto peer = own(g_socket_new_from_fd(sockets[1], nullptr));
		CHECK(fcntl(sockets[1], F_SETFL, 0) == 0);
		std::jthread serve([&] {
			auto read = [&](size_t n) {
				std::string data(n, 0);
				CHECK(recv(sockets[1], data.data(), n, MSG_WAITALL) == static_cast<ssize_t>(n));
				return data;
			};
			auto send = [&](const std::string& data) {
				CHECK(::send(sockets[1], data.data(), data.size(), MSG_NOSIGNAL) ==
					  static_cast<ssize_t>(data.size()));
			};
			auto header = read(12);
			CHECK(header[0] == 'l' && header[2] == 11);
			if (refuse) {
				send(std::string("\0\4\13\0\0\0\1\0no!\n", 12));
				return;
			}
			CHECK(header[6] == 18 && header[8] == 16);
			CHECK(read(20).substr(0, 18) == "MIT-MAGIC-COOKIE-1");
			CHECK(read(16) == "secret-cookie-16");
			std::string setup(8 + 32 + 40 + 40, 0);
			setup[0] = 1;
			setup[6] = 28;
			setup[8 + 20] = 2;
			setup[8 + 32 + 40] = 42;
			send(setup);
			auto intern = read(20);
			CHECK(intern[0] == 16 && intern[2] == 5 && intern.substr(8, 10) == "AT_SPI_BUS");
			std::string mapping(32, 0), generic(36, 0), atom(32, 0);
			mapping[0] = 34;
			generic[0] = 35;
			generic[4] = 1;
			atom[0] = atom[2] = 1;
			atom[8] = 77;
			send(mapping + generic + atom);
			auto request = read(24);
			CHECK(request[4] == 42 && request[8] == 77 && request[12] == 31);
			std::string property(32, 0);
			property[0] = 1;
			property[1] = 8;
			property[2] = 2;
			property[4] = 4;
			property[8] = 31;
			property[16] = 13;
			send(property + std::string("unix:path=/x\0\0\0\0", 16));
		});
		Attempt attempt(2s, nullptr, "mock X11");
		if (refuse) {
			try {
				exchange(attempt, client.get(), {}, 0);
				CHECK(false);
			} catch (const Error& e) {
				CHECK(e.failure.kind == FailureKind::Refused && std::string_view(e.what()).ends_with("no!"));
			}
		} else
			CHECK(exchange(attempt, client.get(), "secret-cookie-16", 1) == "unix:path=/x");
	}
}
} // namespace
void checkCodec() {
	decodeFields();
	events();
	x11Protocol();
}
} // namespace checks
