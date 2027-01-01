// Draws the app icon: swift Tools/icon.swift SDR/Assets.xcassets/AppIcon.appiconset/icon.png
import AppKit
let size = 1024.0
let ctx = CGContext(data: nil, width: 1024, height: 1024, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
let gradient = CGGradient(colorsSpace: nil, colors: [CGColor(red: 0.03, green: 0.16, blue: 0.17, alpha: 1), CGColor(red: 0.02, green: 0.06, blue: 0.10, alpha: 1)] as CFArray, locations: [0, 1])!
ctx.drawLinearGradient(gradient, start: CGPoint(x: 0, y: size), end: CGPoint(x: 0, y: 0), options: [])
let heights = [0.10, 0.18, 0.13, 0.30, 0.22, 0.62, 0.34, 0.20, 0.44, 0.16, 0.24, 0.11]
let left = 142.0, step = (size - 2 * left) / Double(heights.count), width = step * 0.62
for (i, h) in heights.enumerated() {
    let peak = h > 0.6
    ctx.setFillColor(peak ? CGColor(red: 1, green: 0.66, blue: 0.2, alpha: 1) : CGColor(red: 0.2, green: 0.83, blue: 0.45, alpha: 0.55 + h))
    let height = h * 900
    ctx.addPath(CGPath(roundedRect: CGRect(x: left + Double(i) * step + (step - width) / 2, y: (size - height) / 2, width: width, height: height), cornerWidth: width / 2, cornerHeight: width / 2, transform: nil))
    ctx.fillPath()
}
let rep = NSBitmapImageRep(cgImage: ctx.makeImage()!)
try! rep.representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: CommandLine.arguments[1]))
