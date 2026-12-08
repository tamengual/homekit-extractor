import UIKit

/// Headless entry point: no window. All work happens in StateRun,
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

/// The macOS 27 SDK traps apps that don't adopt the UIScene lifecycle, so the
/// app declares one scene and gives it no window: nothing is shown.
final class SceneDelegate: UIResponder, UIWindowSceneDelegate {
    var window: UIWindow?
}
