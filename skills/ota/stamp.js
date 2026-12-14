// Draws the OTA ribbon on an app icon. No dependencies:
//   osascript -l JavaScript stamp.js <square icon> <sharp icon or ""> <output folder> <pixels> [pixels...]
// The sharp icon may have transparent rounded corners. The square one behind it fills them.
ObjC.import('AppKit')

function run(args) {
  const [base, sharp, folder, ...sizes] = args
  const images = [base, sharp].filter(Boolean).map(path => {
    const image = $.NSImage.alloc.initWithContentsOfFile(path)
    if (image.isNil()) throw new Error('cannot read ' + path)
    return image
  })
  for (const size of sizes.map(Number)) {
    const bitmap = $.NSBitmapImageRep.alloc.initWithBitmapDataPlanesPixelsWidePixelsHighBitsPerSampleSamplesPerPixelHasAlphaIsPlanarColorSpaceNameBytesPerRowBitsPerPixel(
      null, size, size, 8, 4, true, false, $.NSDeviceRGBColorSpace, 0, 0)
    $.NSGraphicsContext.saveGraphicsState
    const context = $.NSGraphicsContext.graphicsContextWithBitmapImageRep(bitmap)
    $.NSGraphicsContext.setCurrentContext(context)
    context.setImageInterpolation($.NSImageInterpolationHigh)
    for (const image of images) image.drawInRect($.NSMakeRect(0, 0, size, size))

    // A band across the bottom left corner, on a 1024 grid.
    const unit = size / 1024, at = (x, y) => $.NSMakePoint(x * unit, y * unit)
    const ribbon = $.NSBezierPath.bezierPath
    ribbon.moveToPoint(at(0, 452))
    ribbon.lineToPoint(at(452, 0))
    ribbon.lineToPoint(at(212, 0))
    ribbon.lineToPoint(at(0, 212))
    ribbon.closePath
    $.NSColor.colorWithSRGBRedGreenBlueAlpha(1, .54, 0, 1).setFill
    ribbon.fill

    const font = $.NSFont.systemFontOfSizeWeight(160 * unit, .4)
    const text = $('OTA'), style = $({
      [ObjC.unwrap($.NSFontAttributeName)]: font,
      [ObjC.unwrap($.NSForegroundColorAttributeName)]: $.NSColor.colorWithSRGBRedGreenBlueAlpha(.1, .1, .1, 1),
    })
    const turn = $.NSAffineTransform.transform
    turn.translateXByYBy(166 * unit, 166 * unit)
    turn.rotateByDegrees(-45)
    turn.concat
    text.drawAtPointWithAttributes($.NSMakePoint(-text.sizeWithAttributes(style).width / 2, font.descender - font.capHeight / 2), style)
    $.NSGraphicsContext.restoreGraphicsState

    const png = bitmap.representationUsingTypeProperties($.NSBitmapImageFileTypePNG, $({}))
    if (!png.writeToFileAtomically(`${folder}/${size}.png`, true)) throw new Error('cannot write ' + folder)
  }
}
