package com.heterokb.mobile;

import ai.onnxruntime.*;
import android.graphics.*;
import java.io.*;
import java.nio.FloatBuffer;
import java.util.*;
import java.util.zip.ZipFile;

/** PP-OCRv4 mobile with an optional v5 photo detector. Bound memory and retries per frame. */
final class PhoneOcr implements AutoCloseable {
    private final OrtEnvironment env=OrtEnvironment.getEnvironment();
    private OrtSession det,rec;
    private final String[] alphabet;
    PhoneOcr(File file) throws Exception { this(file,null); }
    PhoneOcr(File file,File detector) throws Exception {
        try(ZipFile archive=new ZipFile(file); OrtSession.SessionOptions options=new OrtSession.SessionOptions()) {
            options.setIntraOpNumThreads(2);
            options.setInterOpNumThreads(1);
            det=detector==null?model(archive,"det",options):env.createSession(detector.getAbsolutePath(),options);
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
    private static class Reading {
        final String text;
        final float score;
        Reading(String text,float score) { this.text=text;this.score=score; }
    }

    private Reading line(Bitmap b) throws Exception {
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
        return new Reading(text.toString().trim(),count==0?0:confidence/count);
    }

    String read(Bitmap b) throws Exception { return read(b,null,0); }
    boolean uncertain;

    String photo(Bitmap b,PhotoScene scene) throws Exception {
        Set<String> found=new LinkedHashSet<>();
        for(int angle:new int[]{0,90,-90}) {
            if(angle!=0 && !scene.storage() && !vertical) break;
            Matrix turn=new Matrix();
            turn.postRotate(angle);
            Bitmap view=angle==0?b:Bitmap.createBitmap(b,0,0,b.getWidth(),b.getHeight(),turn,false);
            try {
                String lines=read(view,scene,angle);
                if(!lines.isEmpty()) Collections.addAll(found,lines.split("\n"));
            } finally { if(view!=b) view.recycle(); }
        }
        return String.join("\n",found);
    }

    private boolean vertical;
    private String read(Bitmap b,PhotoScene scene,int angle) throws Exception {
        int bw=b.getWidth(),bh=b.getHeight();
        int limit=scene==null || angle!=0?960:Math.min(1440,Math.max(1280,Math.max(bw,bh)));
        float scale=(float)limit/Math.max(bw,bh);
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
            if(scene!=null) {
                if(angle==0 && d-t>2*(r-l)) vertical=true;
                if(d-t>r-l && !(d-t<1.5f*(r-l) && angle==0 && scene.sign((l+r)*.5f/w,(t+d)*.5f/h))) continue;
            }
            boxes.add(new Rect(l,t,r+1,d+1));
        }
        boxes.sort(Comparator.comparingInt((Rect a)->a.centerY()*bh/h/16).thenComparingInt(a->a.left));
        if(scene!=null) {
            // A nearby smaller label can sit above the baseline of the larger text.
            // Keep the two in reading order even if their centers span different rows.
            for(int i=1;i<boxes.size();i++) {
                Rect a=boxes.get(i-1),c=boxes.get(i);
                if(c.right<=a.left && a.left-c.right<c.height()*3 &&
                    Math.abs(a.centerY()-c.centerY())<=c.height()/2) Collections.swap(boxes,i-1,i);
            }
        }
        List<String> lines=new ArrayList<>();
        Rect previous=null;
        int retries=12;
        for(Rect box:boxes) {
            int pad=Math.max(3,box.height()*2/3);
            int top=box.top-pad,bottom=box.bottom+pad;
            if(scene!=null) {
                // Keep a small second row (e.g. opening hours) out of this line crop.
                for(Rect other:boxes) {
                    if(other==box || other.right<=box.left || other.left>=box.right) continue;
                    if(other.bottom<=box.top) top=Math.max(top,(box.top+other.bottom)/2);
                    if(other.top>=box.bottom) bottom=Math.min(bottom,box.bottom+(other.top-box.bottom)/3);
                }
            }
            int left=Math.max(0,box.left-pad)*bw/w,right=Math.min(w,box.right+pad)*bw/w;
            top=Math.max(0,top)*bh/h;
            bottom=Math.min(h,bottom)*bh/h;
            if(right<=left || bottom<=top) continue;
            Reading best=recognize(b,left,top,right,bottom);
            if(scene==null) {
                if(best.score>=.64f && !best.text.isEmpty()) lines.add(best.text);
                continue;
            }
            boolean small=box.height()*bh/h<18;
            if(retries>0 && (small || best.score<.94f || best.text.length()<2)) {
                retries--;
                Reading[] candidates={best,null,null};
                for(int k=1;k<=2;k++) {
                    int margin=Math.max(2,box.height()/(k==1?4:2));
                    int t=Math.max(top,(box.top-margin)*bh/h),d=Math.min(bottom,(box.bottom+margin)*bh/h);
                    int l=Math.max(left,(box.left-box.height()/2)*bw/w);
                    int r=Math.min(right,(box.right+box.height()/2)*bw/w);
                    candidates[k]=d>t && r>l?recognize(b,l,t,r,d):best;
                }
                float high=-1;
                for(Reading choice:candidates) {
                    float score=choice.score;
                    if(choice.text.length()<2) score-=.35f;
                    for(Reading other:candidates)
                        if(other!=choice && choice.text.equals(other.text)) score+=.08f;
                    if(score>high) { best=choice;high=score; }
                }
                if(!best.text.equals(candidates[0].text)) uncertain=true;
            }
            float threshold=angle!=0?.87f:small?.84f:.72f;
            if(best.score<threshold || best.text.length()<2) continue;
            if(best.score<.85f || small) uncertain=true;
            float x=box.exactCenterX()/w,y=box.exactCenterY()/h;
            String value=best.text;
            // Preserve spacing for a separate, nearby alphanumeric suffix.
            if(previous!=null && angle==0 && value.matches("[a-zA-Z0-9]{2,8}") &&
                box.left>=previous.right && box.left-previous.right<3*previous.height() &&
                Math.abs(box.centerY()-previous.centerY())<=previous.height()/2) {
                int i=lines.size()-1;
                lines.set(i,lines.get(i)+" "+value);
            } else {
                lines.add(angle==0?scene.locateText(value,x,y):angle>0?
                    scene.locateText(value,y,1-x):scene.locateText(value,1-y,x));
            }
            previous=box;
        }
        return String.join("\n",lines);
    }

    private Reading recognize(Bitmap b,int l,int t,int r,int d) throws Exception {
        Bitmap crop=Bitmap.createBitmap(b,l,t,r-l,d-t);
        try { return line(crop); }
        finally { if(crop!=b) crop.recycle(); }
    }
}
