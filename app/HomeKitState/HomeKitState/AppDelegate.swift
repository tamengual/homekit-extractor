import UIKit

/// Headless entry point: no window, no scene. All work happens in StateRun,
/// which prints one JSON document to stdout and exits the process.
@main
final class AppDelegate: UIResponder, UIApplicationDelegate {
    var window: UIWindow?
    private var run: StateRun?

    func application(
        _ application: UIApplication,
        didFinishLaunchingWithOptions launchOptions: [UIApplication.LaunchOptionsKey: Any]?
    ) -> Bool {
        let run = StateRun()
        self.run = run
        Task { @MainActor in await run.start() }
        return true
    }
}
