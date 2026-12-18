import SwiftUI

@main
struct NpiaMobileApp: App {
    @UIApplicationDelegateAdaptor(AppDelegate.self) private var appDelegate
    @State private var model = AppModel()

    var body: some Scene {
        WindowGroup {
            RootView()
                .modifier(KpageSignInAlert()) // a kpage sign-in's code question, on any screen
                .environment(model)
                .appTheme()
        }
    }
}
