import SwiftUI

enum BeskarTheme {
    static let bg = Color(red: 0.02, green: 0.02, blue: 0.03)          // #050507
    static let panel = Color(red: 0.07, green: 0.09, blue: 0.13)       // slate-900
    static let steel = Color(red: 0.39, green: 0.45, blue: 0.55)       // #64748B
    static let silver = Color(red: 0.89, green: 0.91, blue: 0.94)      // #E2E8F0
    static let accent = Color(red: 0.98, green: 0.45, blue: 0.09)      // #F97316
    static let okGreen = Color(red: 0.20, green: 0.83, blue: 0.60)
    static let warnRed = Color(red: 0.94, green: 0.27, blue: 0.27)
}

struct BeskarButtonStyle: ButtonStyle {
    var highlighted: Bool = false
    var compact: Bool = false

    func makeBody(configuration: Configuration) -> some View {
        configuration.label
            .font(compact ? .system(size: 12, weight: .semibold) : .system(size: 13, weight: .semibold))
            .foregroundColor(highlighted ? .black : BeskarTheme.silver)
            .padding(.horizontal, compact ? 10 : 12)
            .padding(.vertical, compact ? 6 : 8)
            .background(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .fill(
                        highlighted
                            ? (configuration.isPressed ? BeskarTheme.accent.opacity(0.8) : BeskarTheme.accent)
                            : (configuration.isPressed ? BeskarTheme.steel.opacity(0.45) : BeskarTheme.panel)
                    )
            )
            .overlay(
                RoundedRectangle(cornerRadius: 10, style: .continuous)
                    .stroke(
                        highlighted ? BeskarTheme.accent : BeskarTheme.steel.opacity(0.4),
                        lineWidth: 1
                    )
            )
            .scaleEffect(configuration.isPressed ? 0.96 : 1.0)
            .animation(.easeOut(duration: 0.1), value: configuration.isPressed)
    }
}
