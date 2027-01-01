#pragma once

#include "model.hpp"

namespace vbuf {

inline constexpr size_t MAX_DEPTH = 1000;
struct Mark {
	string path;
	bool childReuse, escalate;
	Context childCtx;
};
string nameForUrl(string_view url);
string stripFiller(string_view text);
uint64_t nvdaStates(States raw, uint32_t role);
void replacePrefix(Words& out, int32_t handle, int32_t id);
vector<const string*> embeddedChildren(const Object& o, const Objects& objects, size_t count);

class Renderer {
  public:
	Renderer(const Objects& objects, int32_t handle, const string& root, bool prefixOnly, const Paths& reuse,
		optional<uint64_t> docId = {});
	void render(const string& path, Context ctx = {});
	void replace(const string& path);
	Words out;
	Ids namedIds;
	bool stopped = false;
	size_t nodes = 0;
	vector<Mark> marks;

  private:
	const Objects& objects;
	int32_t handle;
	const string root;
	bool prefixOnly;
	const Paths& reuse;
	optional<uint64_t> docId;
	std::unordered_set<const Object*> seen;
	size_t units = 0, usefulUnits = 0;
	string_view language;
	Words attrBuf;
	struct Deferred {
		const string* path;
		Context ctx;
		string_view language;
	};
	vector<Deferred> deferred;

	struct Node;
	optional<int32_t> resolve(const string& path) { return idOf(path, docId, &namedIds); }
	void node(const string& path, Context ctx, bool start, size_t depth);
	void child(const string& path, Context ctx, size_t depth);
	void open(Node& n);
	void contents(Node& n);
	void text(string_view s, string_view lang);
	void text(string_view s) { text(s, language); }
	void textWithLeaves(string_view s, const Object& obj, size_t& next);
	void embedded(Node& n);
	string_view linkUri(const Object& o) const;
	string_view comboValue(const Object& o) const;
	Context inherited(const string& path, size_t& depth);
};

} // namespace vbuf
