#include "model.hpp"

namespace vbuf {

NamedPaths named;

int32_t NamedPaths::allocate() {
	const int32_t first = next;
	do {
		int32_t id = next;
		next = next == INT32_MIN + 1 ? -2 : next - 1;
		if (!entries.contains(id)) return id;
	} while (next != first);
	return 0;
}

void NamedPaths::drop(int32_t id) {
	auto& entry = entries.at(id);
	if (!--entry.references) {
		ids.erase(entry.path);
		entries.erase(id);
	}
}

int32_t NamedPaths::id(const string& path, optional<uint64_t> doc) {
	std::lock_guard lock(mutex);
	auto found = ids.find(path);
	int32_t id;
	if (found == ids.end()) {
		id = allocate();
		if (!id) return 0;
		entries.emplace(id, Entry{path, 0, unscoped.end()});
		ids.emplace(path, id);
	} else {
		id = found->second;
	}
	auto& entry = entries.at(id);
	if (doc) {
		if (documents[*doc].insert(id).second) {
			if (!entry.references && entry.position != unscoped.end()) unscoped.erase(entry.position);
			++entry.references;
		}
	} else if (!entry.references) {
		if (entry.position == unscoped.end()) {
			entry.position = unscoped.insert(unscoped.end(), id);
		} else {
			unscoped.splice(unscoped.end(), unscoped, entry.position);
		}
		if (unscoped.size() > limit) {
			auto oldest = unscoped.front();
			ids.erase(entries.at(oldest).path);
			entries.erase(oldest);
			unscoped.pop_front();
		}
	}
	return id;
}

optional<string> NamedPaths::path(int32_t id) {
	std::lock_guard lock(mutex);
	if (auto* e = lookup(entries, id)) return e->path;
	return {};
}

void NamedPaths::cloneDoc(uint64_t from, uint64_t to) {
	if (from == to) return;
	std::lock_guard lock(mutex);
	if (auto* source = lookup(documents, from)) {
		auto& dest = documents[to];
		for (auto id : *source)
			if (dest.insert(id).second) ++entries.at(id).references;
	}
}

void NamedPaths::pruneDoc(uint64_t doc, const Ids& keep) {
	std::lock_guard lock(mutex);
	if (auto* set = lookup(documents, doc)) {
		std::erase_if(*set, [&](auto id) {
			if (keep.contains(id)) return false;
			drop(id);
			return true;
		});
		if (set->empty()) documents.erase(doc);
	}
}

void NamedPaths::detachDocPaths(uint64_t doc, const Strings& paths, const Ids& keep) {
	if (paths.empty()) return;
	std::lock_guard lock(mutex);
	if (auto* set = lookup(documents, doc)) {
		for (auto& path : paths) {
			if (auto* id = lookup(ids, path); id && !keep.contains(*id) && set->erase(*id)) drop(*id);
		}
		if (set->empty()) documents.erase(doc);
	}
}

void NamedPaths::clear() {
	std::lock_guard lock(mutex);
	ids.clear();
	entries.clear();
	documents.clear();
	unscoped.clear();
	// Never recycle the last document's IDs after a restart.
}

namespace {
string_view tail(string_view path) {
	return path.substr(path.rfind('/') + 1);
}
optional<int32_t> numeric(string_view s) {
	uint32_t n;
	if (s.starts_with('+')) s.remove_prefix(1);
	auto [end, ec] = std::from_chars(s.data(), s.data() + s.size(), n);
	if (ec == std::errc{} && end == s.data() + s.size()) return static_cast<int32_t>(n);
	return {};
}
} // namespace

bool isNamedPath(string_view path) {
	auto s = tail(path);
	return !s.empty() && s != "root" && !numeric(s);
}

optional<int32_t> idOf(const string& path, optional<uint64_t> doc, Ids* used) {
	auto s = tail(path);
	if (s.empty() || s == "root") return {};
	if (auto n = numeric(s)) return n;
	auto id = named.id(path, doc);
	if (doc && used) used->insert(id);
	return id;
}

} // namespace vbuf
