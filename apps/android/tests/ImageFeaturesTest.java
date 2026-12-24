package com.heterokb.mobile;

import java.io.*;
import java.nio.*;

public final class ImageFeaturesTest {
    private static ImageFeatures sample(int column,boolean flip) {
        FloatBuffer data=FloatBuffer.allocate(257*384);
        data.put(column,1f);
        for(int i=0;i<256;i++) {
            int x=(i%16)/4;
            data.put((i+1)*384+column+1+(flip?3-x:x),10f);
        }
        return ImageFeatures.pool(data);
    }

    public static void main(String[] args) throws Exception {
        ImageFeatures a=sample(0,false);
        assert a.bytes.length==6528;
        assert a.similarity(new ImageFeatures(a.bytes.clone()))>.9999f;
        assert a.similarity(sample(0,true))>.9999f;
        assert a.similarity(sample(12,false))==0;
        try {
            ImageFeatures.pool(FloatBuffer.allocate(257*384));
            throw new AssertionError("zero tokens");
        } catch(IllegalArgumentException expected) {}
        System.out.println("PASS quantized image features, moved patches and unrelated objects");
        if(args.length==0) return;
        // Optional host-only evaluation. Frozen gallery, then separate queries per view.
        try(DataInputStream data=new DataInputStream(new BufferedInputStream(new FileInputStream(args[0])))) {
            ImageFeatures[] gallery=new ImageFeatures[20];
            for(int i=0;i<20;i++) gallery[i]=read(data);
            for(int view:new int[]{30,60,90,180}) {
                int first=0,top3=0;
                for(int i=0;i<20;i++) {
                    ImageFeatures q=read(data);
                    float target=q.similarity(gallery[i]);
                    int ahead=0;
                    for(ImageFeatures x:gallery) if(q.similarity(x)>target) ahead++;
                    if(target>=ImageFeatures.MIN_SCORE && ahead==0) first++;
                    if(target>=ImageFeatures.MIN_SCORE && ahead<3) top3++;
                }
                System.out.println(view+" deg first="+first+"/20 top3="+top3+"/20");
            }
        }
    }
    private static ImageFeatures read(DataInputStream in) throws IOException {
        byte[] raw=new byte[257*384*4];
        in.readFully(raw);
        return ImageFeatures.pool(ByteBuffer.wrap(raw).order(ByteOrder.LITTLE_ENDIAN).asFloatBuffer());
    }
}
