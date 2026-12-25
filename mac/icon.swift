// Draws the app's icon: a container that drips.
//
//   swift mac/icon.swift OUT.iconset
//
// `mac/hemodock.icns` was made from it, so this is only needed when the icon changes:
//
//   swift mac/icon.swift /tmp/hemodock.iconset && iconutil -c icns /tmp/hemodock.iconset -o mac/hemodock.icns
import AppKit

func color(_ rgb: Int) -> CGColor {
    CGColor(red: CGFloat(rgb >> 16 & 255) / 255, green: CGFloat(rgb >> 8 & 255) / 255, blue: CGFloat(rgb & 255) / 255, alpha: 1)
}

func fill(_ c: CGContext, _ path: CGPath, from top: Int, to bottom: Int) {
    let box = path.boundingBox
    let shades = CGGradient(colorsSpace: CGColorSpace(name: CGColorSpace.sRGB), colors: [color(top), color(bottom)] as CFArray, locations: [0, 1])!
    c.saveGState()
    c.addPath(path)
    c.clip()
    c.drawLinearGradient(shades, start: CGPoint(x: 0, y: box.maxY), end: CGPoint(x: 0, y: box.minY), options: [])
    c.restoreGState()
}

/// Draws on a square of 1024 by 1024, with the origin at the bottom left.
func draw(_ c: CGContext) {
    // Apple's own shape and margin for icons.
    let tile = CGPath(roundedRect: CGRect(x: 100, y: 100, width: 824, height: 824), cornerWidth: 186, cornerHeight: 186, transform: nil)
    fill(c, tile, from: 0x3b272f, to: 0x140d10)

    // From here on the tile is 200 by 200, with the origin at its top left.
    var place = CGAffineTransform(a: 4.12, b: 0, c: 0, d: -4.12, tx: 100, ty: 924)

    // The container's lower edge runs down in four drips, from right to left. `ends` is how far down each one is straight.
    let container = CGMutablePath()
    container.move(to: CGPoint(x: 30, y: 58))
    container.addQuadCurve(to: CGPoint(x: 42, y: 46), control: CGPoint(x: 30, y: 46))
    container.addLine(to: CGPoint(x: 158, y: 46))
    container.addQuadCurve(to: CGPoint(x: 170, y: 58), control: CGPoint(x: 170, y: 46))
    let ends: [CGFloat] = [140, 162, 134, 150]
    for (i, end) in ends.enumerated() {
        let right = 170 - CGFloat(i) * 40
        container.addArc(center: CGPoint(x: right - 10, y: end), radius: 10, startAngle: 0, endAngle: .pi, clockwise: false)
        if i < ends.count - 1 {
            container.addArc(center: CGPoint(x: right - 30, y: 132), radius: 10, startAngle: 0, endAngle: .pi, clockwise: true)
        }
    }
    container.closeSubpath()
    fill(c, container.copy(using: &place)!, from: 0xff6b7d, to: 0xc9203a)

    // Its ribs.
    c.setFillColor(color(0x2a171d))
    for x in [46, 77, 108, 139] {
        c.addPath(CGPath(roundedRect: CGRect(x: x, y: 64, width: 15, height: 46), cornerWidth: 7.5, cornerHeight: 7.5, transform: &place))
    }
    c.fillPath()
}

let out = CommandLine.arguments[1]
try FileManager.default.createDirectory(atPath: out, withIntermediateDirectories: true)
for size in [16, 32, 128, 256, 512] {
    for scale in [1, 2] {
        let pixels = size * scale
        let c = CGContext(data: nil, width: pixels, height: pixels, bitsPerComponent: 8, bytesPerRow: 0, space: CGColorSpace(name: CGColorSpace.sRGB)!, bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue)!
        c.interpolationQuality = .high
        c.scaleBy(x: CGFloat(pixels) / 1024, y: CGFloat(pixels) / 1024)
        draw(c)
        let png = NSBitmapImageRep(cgImage: c.makeImage()!).representation(using: .png, properties: [:])!
        try png.write(to: URL(fileURLWithPath: "\(out)/icon_\(size)x\(size)\(scale == 2 ? "@2x" : "").png"))
    }
}
