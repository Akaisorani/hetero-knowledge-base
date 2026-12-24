package com.heterokb.mobile;

import java.nio.FloatBuffer;

/** DINOv2-S/14 CLS and pooled patch tokens. No detector labels or text in the index. */
final class ImageFeatures {
    // Bump for changes to model weights, preprocessing or packing.
    static final String VERSION="dino-3afdc8bc-grid4-v1";
    static final float MIN_SCORE=.38f;
    private static final int DIM=384,SIDE=16,CELL=4,ROWS=1+16;
    final byte[] bytes;
    private final float[] inverse=new float[ROWS];

    ImageFeatures(byte[] bytes) {
        if(bytes.length!=ROWS*DIM) throw new IllegalArgumentException();
        this.bytes=bytes;
        for(int i=0;i<ROWS;i++) {
            int n=dot(i,this,i);
            if(n==0) throw new IllegalArgumentException();
            inverse[i]=(float)(1/Math.sqrt(n));
        }
    }

    static ImageFeatures pool(FloatBuffer tokens) {
        if(tokens.remaining()!=(1+SIDE*SIDE)*DIM) throw new IllegalArgumentException();
        float[][] sums=new float[ROWS][DIM];
        tokens.get(sums[0]);
        for(int y=0;y<SIDE;y++) for(int x=0;x<SIDE;x++) {
            float[] row=sums[1+y/CELL*(SIDE/CELL)+x/CELL];
            for(int k=0;k<DIM;k++) row[k]+=tokens.get();
        }
        // Per-row symmetric quantization. Cosine cancels the scale (and cell count).
        byte[] bytes=new byte[ROWS*DIM];
        for(int i=0;i<ROWS;i++) {
            float largest=0;
            for(float v:sums[i]) largest=Math.max(largest,Math.abs(v));
            if(!Float.isFinite(largest) || largest==0) throw new IllegalArgumentException();
            for(int k=0;k<DIM;k++) bytes[i*DIM+k]=(byte)Math.round(127*sums[i][k]/largest);
        }
        return new ImageFeatures(bytes);
    }

    private int dot(int i,ImageFeatures other,int j) {
        int sum=0,a=i*DIM,b=j*DIM;
        for(int k=0;k<DIM;k++) sum+=bytes[a+k]*other.bytes[b+k];
        return sum;
    }

    // Each query region may occur anywhere in the saved photo.
    float similarity(ImageFeatures saved) {
        float global=dot(0,saved,0)*inverse[0]*saved.inverse[0],local=0;
        for(int i=1;i<ROWS;i++) {
            float best=-1;
            for(int j=1;j<ROWS;j++)
                best=Math.max(best,dot(i,saved,j)*inverse[i]*saved.inverse[j]);
            local+=best;
        }
        return .65f*global+.35f*local/(ROWS-1);
    }
}
