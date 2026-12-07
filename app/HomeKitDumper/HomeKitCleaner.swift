import Foundation
import HomeKit

/// Applies an approved cleanup plan (~/Documents/homekit_cleanup_plan.json):
/// delete listed automations, enable listed automations, delete listed empty scenes.
/// Every item is matched by uniqueIdentifier AND name against the live home.
/// Nothing changes until apply() is called after the preview.
@MainActor
final class HomeKitCleaner: NSObject, ObservableObject, HMHomeManagerDelegate {
    @Published var preview = ""
    @Published var log = ""
    @Published var ready = false
    @Published var busy = false

    private var manager: HMHomeManager?
    private var home: HMHome?
    private var toDelete: [HMTrigger] = []
    private var toEnable: [HMTrigger] = []
    private var scenesToDelete: [HMActionSet] = []

    private struct Item: Decodable { let id: String; let name: String }
    private struct Plan: Decodable {
        let deleteTriggers: [Item]
        let enableTriggers: [Item]
        let deleteEmptyScenes: [Item]
    }

    private var docs: URL {
        FileManager.default.urls(for: .documentDirectory, in: .userDomainMask).first!
    }

    func load() {
        busy = true
        preview = "Loading home..."
        manager = HMHomeManager()
        manager?.delegate = self
    }

    nonisolated func homeManagerDidUpdateHomes(_ manager: HMHomeManager) {
        Task { @MainActor in self.buildPreview(manager) }
    }

    private func buildPreview(_ manager: HMHomeManager) {
        defer { busy = false }
        guard let home = manager.primaryHome ?? manager.homes.first else {
            preview = "No home found."; return
        }
        self.home = home
        let url = docs.appendingPathComponent("homekit_cleanup_plan.json")
        guard let data = try? Data(contentsOf: url),
              let plan = try? JSONDecoder().decode(Plan.self, from: data) else {
            preview = "Plan not found or unreadable at \(url.path)"; return
        }
        let triggers = Dictionary(uniqueKeysWithValues: home.triggers.map { ($0.uniqueIdentifier.uuidString, $0) })
        let sets = Dictionary(uniqueKeysWithValues: home.actionSets.map { ($0.uniqueIdentifier.uuidString, $0) })
        var lines: [String] = []
        var problems: [String] = []

        toDelete = plan.deleteTriggers.compactMap { item in
            guard let t = triggers[item.id] else { lines.append("  (already gone) \(item.name)"); return nil }
            guard t.name == item.name else { problems.append("name mismatch: \(item.name) vs \(t.name)"); return nil }
            return t
        }
        toEnable = plan.enableTriggers.compactMap { item in
            guard let t = triggers[item.id], t.name == item.name else { problems.append("missing/renamed: \(item.name)"); return nil }
            return t
        }
        // Scenes still referenced by any automation that survives are kept.
        let deleting = Set(toDelete.map { $0.uniqueIdentifier })
        let referenced = Set(home.triggers.filter { !deleting.contains($0.uniqueIdentifier) }
            .flatMap { $0.actionSets.map { $0.uniqueIdentifier } })
        scenesToDelete = plan.deleteEmptyScenes.compactMap { item in
            guard let s = sets[item.id] else { lines.append("  (already gone) scene \(item.name)"); return nil }
            guard s.name == item.name else { problems.append("scene name mismatch: \(item.name)"); return nil }
            guard s.actionSetType == HMActionSetTypeUserDefined, s.actions.isEmpty else {
                problems.append("scene not empty or built-in, skipped: \(item.name)"); return nil
            }
            guard !referenced.contains(s.uniqueIdentifier) else {
                problems.append("scene still used by a kept automation, skipped: \(item.name)"); return nil
            }
            return s
        }
        preview = (["Home: \(home.name)",
                    "Delete \(toDelete.count) automations:"] + toDelete.map { "  - \($0.name)" } +
                   ["Enable \(toEnable.count) automations:"] + toEnable.map { "  + \($0.name)" } +
                   ["Delete \(scenesToDelete.count) empty scenes:"] + scenesToDelete.map { "  - \($0.name)" } +
                   lines + (problems.isEmpty ? [] : ["PROBLEMS (these items are skipped):"] + problems.map { "  ! \($0)" }))
            .joined(separator: "\n")
        try? preview.write(to: docs.appendingPathComponent("homekit_cleanup_preview.txt"), atomically: true, encoding: .utf8)
        ready = true
    }

    func apply() {
        guard let home, ready else { return }
        ready = false
        busy = true
        Task { @MainActor in
            var results: [[String: String]] = []
            @MainActor func record(_ action: String, _ name: String, _ error: Error?) {
                results.append(["action": action, "name": name, "result": error.map { "error: \($0.localizedDescription)" } ?? "ok"])
                log = results.map { "\($0["action"]!) \($0["name"]!): \($0["result"]!)" }.joined(separator: "\n")
            }
            for t in toEnable {
                do { try await t.enable(true); record("enable", t.name, nil) } catch { record("enable", t.name, error) }
            }
            for t in toDelete {
                do { try await home.removeTrigger(t); record("delete", t.name, nil) } catch { record("delete", t.name, error) }
            }
            for s in scenesToDelete {
                do { try await home.removeActionSet(s); record("delete scene", s.name, nil) } catch { record("delete scene", s.name, error) }
            }
            if let data = try? JSONSerialization.data(withJSONObject: results, options: [.prettyPrinted]) {
                try? data.write(to: docs.appendingPathComponent("homekit_cleanup_log.json"), options: .atomic)
            }
            busy = false
        }
    }
}
