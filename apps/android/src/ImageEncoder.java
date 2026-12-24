package com.heterokb.mobile;

import ai.onnxruntime.*;
import android.graphics.Bitmap;
import java.io.File;
import java.nio.FloatBuffer;
import java.util.Collections;

/** A single inference produces both the whole-image and regional descriptors. */
final class ImageEncoder implements AutoCloseable {
    private static final int SIDE=224;
    private final OrtEnvironment env=OrtEnvironment.getEnvironment();
    private final OrtSession model;

    ImageEncoder(File file) throws Exception {
        try(OrtSession.SessionOptions options=new OrtSession.SessionOptions()) {
            options.setIntraOpNumThreads(2);
            options.setInterOpNumThreads(1);
            model=env.createSession(file.getAbsolutePath(),options);
        }
    }
    ImageFeatures encode(Bitmap b) throws Exception {
        int[] pixels=ShelfModel.pixels(b,SIDE,SIDE);
        float[] mean={.485f,.456f,.406f},std={.229f,.224f,.225f};
        float[] input=new float[pixels.length*3];
        for(int ch=0;ch<3;ch++) for(int i=0;i<pixels.length;i++)
            input[ch*pixels.length+i]=(((pixels[i]>>(16-8*ch))&255)/255f-mean[ch])/std[ch];
        try(OnnxTensor tensor=OnnxTensor.createTensor(env,FloatBuffer.wrap(input),new long[]{1,3,SIDE,SIDE});
            OrtSession.Result out=model.run(Collections.singletonMap("pixel_values",tensor))) {
            return ImageFeatures.pool(((OnnxTensor)out.get(0)).getFloatBuffer());
        }
    }
    public void close() throws OrtException { model.close(); }
}
