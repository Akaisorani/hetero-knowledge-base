package com.heterokb.mobile;

import ai.onnxruntime.*;
import android.graphics.*;
import java.io.*;
import java.nio.FloatBuffer;
import java.util.*;
import java.util.zip.ZipFile;

/** PP-OCRv4 mobile. Load weights as data only. Bound working set and line count per frame. */
final class PhoneOcr implements AutoCloseable {
    private final OrtEnvironment env=OrtEnvironment.getEnvironment();
    private OrtSession det,rec;
    private final String[] alphabet;
    PhoneOcr(File file) throws Exception {
        try(ZipFile archive=new ZipFile(file); OrtSession.SessionOptions options=new OrtSession.SessionOptions()) {
            options.setIntraOpNumThreads(2);
            options.setInterOpNumThreads(1);
            det=model(archive,"det",options);
            rec=model(archive,"rec",options);
            alphabet=rec.getMetadata().getCustomMetadata().get("character").split("\n");
        } catch(Exception e) { close(); throw e; }
    }
    private OrtSession model(ZipFile zip,String name,OrtSession.SessionOptions options) throws Exception {
        String path="rapidocr_onnxruntime/models/ch_PP-OCRv4_"+name+"_infer.onnx";
        try(InputStream in=zip.getInputStream(zip.getEntry(path)); ByteArrayOutputStream bytes=new ByteArrayOutputStream()) {
            byte[] chunk=new byte[65536];
            for(int n;(n=in.read(chunk))!=-1;) bytes.write(chunk,0,n);
            return env.createSession(bytes.toByteArray(),options);
        }
    }
    public void close() {
        for(OrtSession s:new OrtSession[]{det,rec}) if(s!=null) try { s.close(); } catch(OrtException ignored) {}
    }

    private FloatBuffer infer(OrtSession model,Bitmap b,int w,int h) throws Exception {
        Bitmap resized=Bitmap.createScaledBitmap(b,w,h,true);
        int size=w*h;
        int[] pixels=new int[size];
        resized.getPixels(pixels,0,w,0,0,w,h);
        if(resized!=b) resized.recycle();
        float[] input=new float[3*size];
        float[] mean={.485f,.456f,.406f},std={.229f,.224f,.225f};
        for(int ch=0;ch<3;ch++) {
            float m=model==det?mean[ch]:.5f,d=model==det?std[ch]:.5f;
            for(int i=0;i<size;i++)
                input[ch*size+i]=(((pixels[i]>>(8*ch))&255)/255f-m)/d;
        }
        try(OnnxTensor x=OnnxTensor.createTensor(env,FloatBuffer.wrap(input),new long[]{1,3,h,w});
            OrtSession.Result y=model.run(Collections.singletonMap(model.getInputNames().iterator().next(),x))) {
            return ((OnnxTensor)y.get(0)).getFloatBuffer();
        }
    }
    private String line(Bitmap b) throws Exception {
        int width=Math.max(32,Math.min(960,Math.round(b.getWidth()*48f/b.getHeight())));
        FloatBuffer scores=infer(rec,b,width,48);
        int n=alphabet.length+2,last=0,count=0;
        float confidence=0;
        StringBuilder text=new StringBuilder();
        for(int start=0;start+n<=scores.limit();start+=n) {
            int best=0;
            for(int i=1;i<n;i++) if(scores.get(start+i)>scores.get(start+best)) best=i;
            if(best!=0 && best!=last) {
                text.append(best<=alphabet.length?alphabet[best-1]:" ");
                confidence+=scores.get(start+best); count++;
            }
            last=best;
        }
        return count>0 && confidence/count>=.64f?text.toString().trim():"";
    }

    String read(Bitmap b) throws Exception {
        int bw=b.getWidth(),bh=b.getHeight();
        float scale=960f/Math.max(bw,bh);
        int w=32*Math.max(1,Math.round(bw*scale/32)),h=32*Math.max(1,Math.round(bh*scale/32));
        FloatBuffer map=infer(det,b,w,h);
        int[] queue=new int[w*h];
        List<Rect> boxes=new ArrayList<>();
        for(int i=0;i<w*h && boxes.size()<40;i++) {
            if(map.get(i)<.3f) continue;
            int l=w,t=h,r=0,d=0,end=1;
            queue[0]=i; map.put(i,0);
            for(int j=0;j<end;j++) {
                int x=queue[j]%w,y=queue[j]/w;
                l=Math.min(l,x); t=Math.min(t,y); r=Math.max(r,x); d=Math.max(d,y);
                for(int u=Math.max(x-1,0);u<=Math.min(w-1,x+1);u++)
                    for(int v=Math.max(y-1,0);v<=Math.min(h-1,y+1);v++) {
                        int k=v*w+u;
                        if(map.get(k)>=.3f) { queue[end++]=k; map.put(k,0); }
                    }
            }
            if(end<14 || r-l<4 || d-t<2) continue;
            int pad=Math.max(3,(d-t+1)*2/3);
            boxes.add(new Rect(Math.max(0,(l-pad)*bw/w),Math.max(0,(t-pad)*bh/h),
                Math.min(bw,(r+1+pad)*bw/w),Math.min(bh,(d+1+pad)*bh/h)));
        }
        boxes.sort(Comparator.comparingInt((Rect a)->a.centerY()/16).thenComparingInt(a->a.left));
        List<String> lines=new ArrayList<>();
        for(Rect box:boxes) {
            if(box.isEmpty()) continue;
            Bitmap crop=Bitmap.createBitmap(b,box.left,box.top,box.width(),box.height());
            try {
                String value=line(crop);
                if(!value.isEmpty()) lines.add(value);
            } finally { if(crop!=b) crop.recycle(); }
        }
        return String.join("\n",lines);
    }
}
