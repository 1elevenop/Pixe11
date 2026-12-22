import SwiftUI

/// The Pixe11 design tokens: Midnight and Light follow the iPhone's setting.
/// The values are those of pc/phonecam/theme.py.
enum Theme {
    static let accent = Color(hex: 0x2057D4)   // cobalt: only for what is live or primary
    static let background = Color(dark: 0x111317, light: 0xF6F4EC)
    static let panel = Color(dark: 0x17191D, light: 0xFFFDF7)
    static let well = Color(dark: 0x0B0C0F, light: 0xE9E6DC)   // the preview
    static let raised = Color(dark: 0x22252B, light: 0xEFECE2)
    static let line = Color(dark: 0xECE9DF, light: 0x17191D, darkAlpha: 0.08, lightAlpha: 0.10)
    static let grid = Color(dark: 0xECE9DF, light: 0x17191D, darkAlpha: 0.08, lightAlpha: 0.09)
    static let text = Color(dark: 0xECE9DF, light: 0x17191D)
    static let textSecondary = Color(dark: 0xA9A69B, light: 0x4E5058)
    static let warning = Color(dark: 0xE3A64D, light: 0xA8701C)

    static func sans(_ size: CGFloat) -> Font { .custom("Geist-Medium", size: size) }
    static func mono(_ size: CGFloat) -> Font { .custom("GeistMono-Medium", size: size) }
}

private extension UIColor {
    convenience init(hex: UInt32, alpha: CGFloat = 1) {
        self.init(red: CGFloat(hex >> 16 & 0xFF) / 255, green: CGFloat(hex >> 8 & 0xFF) / 255,
                  blue: CGFloat(hex & 0xFF) / 255, alpha: alpha)
    }
}

private extension Color {
    init(hex: UInt32) { self.init(uiColor: UIColor(hex: hex)) }

    init(dark: UInt32, light: UInt32, darkAlpha: CGFloat = 1, lightAlpha: CGFloat = 1) {
        self.init(uiColor: UIColor {
            $0.userInterfaceStyle == .light ? UIColor(hex: light, alpha: lightAlpha) : UIColor(hex: dark, alpha: darkAlpha)
        })
    }
}
