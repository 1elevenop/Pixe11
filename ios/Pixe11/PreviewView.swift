import AVFoundation
import SwiftUI

/// The live camera picture.
struct PreviewView: UIViewRepresentable {
    let camera: CameraController

    final class LayerView: UIView {
        override class var layerClass: AnyClass { AVCaptureVideoPreviewLayer.self }
        var previewLayer: AVCaptureVideoPreviewLayer { layer as! AVCaptureVideoPreviewLayer }
    }

    func makeUIView(context: Context) -> LayerView {
        let view = LayerView()
        view.previewLayer.videoGravity = .resizeAspect
        camera.attach(view.previewLayer)
        return view
    }

    func updateUIView(_ view: LayerView, context: Context) {}
}
