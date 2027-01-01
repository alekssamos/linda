#include "bench.hpp"

namespace bench {
namespace {
Json explain(const Failure& kind) {
	switch (kind.kind) {
		case FailureKind::ErrorReply:
			return {{"kind", "error-reply"}, {"name", kind.name},
				{"message", kind.message.empty() ? Json(nullptr) : Json(kind.message)}};
		case FailureKind::Undecodable:
			return {{"kind", "undecodable"}, {"expected", kind.expected}, {"received", kind.received}};
		case FailureKind::NotMade:
			return {{"kind", "not-made"}, {"reason", kind.message}};
		case FailureKind::OverLimit:
			return {{"kind", "over-limit"}};
		case FailureKind::Timeout:
			return {{"kind", "timeout"}};
		default:
			return {{"kind", "connection"}, {"message", kind.message}};
	}
}
} // namespace
Json failures(const std::vector<fetch::CallFailure>& values) {
	Json list = Json::array();
	for (const auto& f : values) {
		list.push_back(Json{{"app", f.app}, {"path", f.path}, {"interface", f.interface},
			{"member", f.member}, {"kind", explain(f.kind)}});
	}
	return list;
}

Json dumpTree(const Tree& tree) {
	Json nodes = Json::object();
	for (const auto& [path, n] : tree.nodes) {
		nodes[path] = {{"parent", maybe(n.parent)}, {"children", n.children},
			{"children_unknown", n.childrenUnknown}, {"index_in_parent", n.indexInParent},
			{"child_count", n.childCount}, {"role", maybe(n.role)}, {"name", maybe(n.name)},
			{"description", maybe(n.description)}, {"states", maybe(n.states)},
			{"interfaces", maybe(n.interfaces)}, {"attributes", maybe(n.attributes)},
			{"text", maybe(n.text)}};
	}
	return {{"bus", tree.bus}, {"root", tree.root}, {"nodes", std::move(nodes)}};
}

Json objectComparison(const ObjectSetComparison& v) {
	return {{"equal", v.equal}, {"missing", v.missing}, {"extra", v.extra}};
}

Json differences(const TreeDiff& v) {
	return {
		{"reference_objects", v.referenceObjects},
		{"other_objects", v.otherObjects},
		{"missing", v.missing},
		{"extra", v.extra},
		{"parent_wrong", v.parentWrong},
		{"child_order_wrong", v.childOrderWrong},
		{"index_wrong", v.indexWrong},
		{"role_wrong", v.roleWrong},
		{"name_wrong", v.nameWrong},
		{"description_wrong", v.descriptionWrong},
		{"states_wrong", v.statesWrong},
		{"interfaces_wrong", v.interfacesWrong},
		{"attributes_wrong", v.attributesWrong},
		{"text_wrong", v.textWrong},
		{"absent", v.absent},
		{"state_bits_wrong", v.stateBitsWrong},
		{"samples", v.samples},
	};
}

Json rules(const MaintenanceStats& v) {
	return {
		{"signals", v.signals},
		{"events_for_unknown_objects", v.eventsForUnknownObjects},
		{"add_accessible_pooled", v.addAccessiblePooled},
		{"add_accessible_updated_existing", v.addAccessibleUpdatedExisting},
		{"add_accessible_pool_full", v.addAccessiblePoolFull},
		{"pooled_items_dropped", v.pooledItemsDropped},
		{"pooled_items_superseded", v.pooledItemsSuperseded},
		{"remove_hints_applied", v.removeHintsApplied},
		{"remove_hints_for_unknown_objects", v.removeHintsForUnknownObjects},
		{"defunct_applied", v.defunctApplied},
		{"children_added_at_index", v.childrenAddedAtIndex},
		{"children_added_with_pooled_data", v.childrenAddedWithPooledData},
		{"children_add_index_did_not_fit", v.childrenAddIndexDidNotFit},
		{"children_add_already_present", v.childrenAddAlreadyPresent},
		{"children_removed", v.childrenRemoved},
		{"children_remove_after_move", v.childrenRemoveAfterMove},
		{"objects_dropped_with_subtrees", v.objectsDroppedWithSubtrees},
		{"children_remove_for_unknown_child", v.childrenRemoveForUnknownChild},
		{"positional_attributes_refetched", v.positionalAttributesRefetched},
		{"documents_walked_on_load", v.documentsWalkedOnLoad},
		{"reconcile_added", v.reconcileAdded},
		{"reconcile_removed", v.reconcileRemoved},
		{"reconcile_moved", v.reconcileMoved},
		{"subtree_moved", v.subtreeMoved},
		{"cycles_refused", v.cyclesRefused},
		{"objects_refused_mirror_full", v.objectsRefusedMirrorFull},
		{"fields_kept_after_failed_call", v.fieldsKeptAfterFailedCall},
		{"retries_scheduled", v.retriesScheduled},
		{"retries_given_up", v.retriesGivenUp},
		{"retries_revived", v.retriesRevived},
		{"states_applied", v.statesApplied},
		{"names_applied", v.namesApplied},
		{"descriptions_applied", v.descriptionsApplied},
		{"roles_applied", v.rolesApplied},
		{"text_patched", v.textPatched},
		{"text_patch_refused", v.textPatchRefused},
		{"text_refetched_not_patched", v.textRefetchedNotPatched},
		{"repairs_requested", v.repairsRequested},
	};
}
} // namespace bench
