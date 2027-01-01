// Puts screenshots side by side: swift Tools/sheet.swift out.png a.png b.png ...
import AppKit
let args = CommandLine.arguments, images = args[2...].compactMap { NSImage(contentsOfFile: $0)?.cgImage(forProposedRect: nil, context: nil, hints: nil) }
let h = 1000, widths = images.map { $0.width * h / $0.height }
let ctx = CGContext(data: nil, width: widths.reduce(0, +) + 12 * images.count, height: h, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpaceCreateDeviceRGB(), bitmapInfo: CGImageAlphaInfo.noneSkipLast.rawValue)!
ctx.interpolationQuality = .high
var x = 0
for (image, w) in zip(images, widths) { ctx.draw(image, in: CGRect(x: x, y: 0, width: w, height: h)); x += w + 12 }
try! NSBitmapImageRep(cgImage: ctx.makeImage()!).representation(using: .png, properties: [:])!.write(to: URL(fileURLWithPath: args[1]))
