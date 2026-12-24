package com.heterokb.mobile;

import ai.onnxruntime.*;
import android.graphics.*;
import java.io.File;
import java.nio.FloatBuffer;
import java.util.*;

/** YOLOv8n-seg COCO, raw predictions and 32 mask prototypes. */
final class ShelfModel {
    private static final String[] LABELS=("人物 自行车 汽车 摩托车 飞机 公交车 火车 卡车 船只 红绿灯 消防栓 停车标志 停车计时器 长椅 鸟 猫 狗 马 羊 牛 "+
        "大象 熊 斑马 长颈鹿 背包 雨伞 手提包 领带 行李箱 飞盘 滑雪板 单板滑雪板 球 风筝 棒球棒 棒球手套 滑板 冲浪板 网球拍 "+
        "瓶子 酒杯 杯子 叉子 餐刀 勺子 碗 香蕉 苹果 三明治 橙子 西兰花 胡萝卜 热狗 披萨 甜甜圈 蛋糕 "+
        "椅子 沙发 盆栽 床 餐桌 马桶 电视 笔记本电脑 鼠标 遥控器 键盘 手机 微波炉 烤箱 烤面包机 水槽 冰箱 "+
        "书本 时钟 花瓶 剪刀 玩偶 吹风机 牙刷").split(" ");
    private static final int SIDE=640,MASK=160,COUNT=8400;

    static PhotoScene scene(File file,Bitmap b) throws Exception {
        int n=PhotoScene.N*PhotoScene.N;
        int[] map=new int[n];
        int[] rgb=pixels(b,512,512);
        float[] mean={.485f,.456f,.406f},std={.229f,.224f,.225f};
        float[] input=new float[3*rgb.length];
        for(int ch=0;ch<3;ch++) for(int i=0;i<rgb.length;i++)
            input[ch*rgb.length+i]=(((rgb[i]>>(16-8*ch))&255)/255f-mean[ch])/std[ch];
        OrtEnvironment env=OrtEnvironment.getEnvironment();
        try(OrtSession.SessionOptions options=new OrtSession.SessionOptions()) {
            options.setIntraOpNumThreads(2);
            options.setInterOpNumThreads(1);
            try(OrtSession model=env.createSession(file.getAbsolutePath(),options);
                OnnxTensor tensor=OnnxTensor.createTensor(env,FloatBuffer.wrap(input),new long[]{1,3,512,512});
                OrtSession.Result out=model.run(Collections.singletonMap(model.getInputNames().iterator().next(),tensor))) {
                FloatBuffer logits=((OnnxTensor)out.get(0)).getFloatBuffer();
                if(logits.limit()!=150*n) throw new IllegalArgumentException();
                for(int id=1;id<150;id++) for(int i=0;i<n;i++)
                    if(logits.get(id*n+i)>logits.get(map[i]*n+i)) map[i]=id;
            }
        }
        PhotoScene scene=new PhotoScene(map);
        if(scene.storage()) {
            int[] r=scene.bounds();
            int w=b.getWidth(),h=b.getHeight(),nSide=PhotoScene.N;
            int l=r[0]*w/nSide,t=r[1]*h/nSide;
            Bitmap unit=Bitmap.createBitmap(b,l,t,Math.max(1,r[2]*w/nSide-l),Math.max(1,r[3]*h/nSide-t));
            try { scene.shelves(new Shelf(pixels(unit,Shelf.N,Shelf.N))); }
            finally { if(unit!=b) unit.recycle(); }
        }
        return scene;
    }
    static int[] pixels(Bitmap b,int w,int h) {
        Bitmap scaled=Bitmap.createScaledBitmap(b,w,h,true);
        int[] px=new int[w*h];
        scaled.getPixels(px,0,w,0,0,w,h);
        if(scaled!=b) scaled.recycle();
        return px;
    }

    static void read(File file,Bitmap b,PhotoScene scene) throws Exception {
        float scale=(float)SIDE/Math.max(b.getWidth(),b.getHeight());
        int w=Math.max(1,Math.round(b.getWidth()*scale)),h=Math.max(1,Math.round(b.getHeight()*scale));
        int left=(SIDE-w)/2,top=(SIDE-h)/2;
        int[] px=pixels(b,w,h);
        float[] input=new float[3*SIDE*SIDE];
        Arrays.fill(input,114f/255);
        for(int y=0;y<h;y++) for(int x=0;x<w;x++) {
            int c=px[y*w+x],i=(y+top)*SIDE+x+left;
            for(int ch=0;ch<3;ch++) input[ch*SIDE*SIDE+i]=((c>>(16-8*ch))&255)/255f;
        }
        OrtEnvironment env=OrtEnvironment.getEnvironment();
        try(OrtSession.SessionOptions options=new OrtSession.SessionOptions()) {
            options.setIntraOpNumThreads(2);
            options.setInterOpNumThreads(1);
            try(OrtSession model=env.createSession(file.getAbsolutePath(),options);
                OnnxTensor tensor=OnnxTensor.createTensor(env,FloatBuffer.wrap(input),new long[]{1,3,SIDE,SIDE});
                OrtSession.Result out=model.run(Collections.singletonMap("input",tensor))) {
                FloatBuffer boxes=((OnnxTensor)out.get(0)).getFloatBuffer(),proto=((OnnxTensor)out.get(1)).getFloatBuffer();
                if(boxes.limit()!=116*COUNT || proto.limit()!=32*MASK*MASK) throw new IllegalArgumentException();
                List<Detection> candidates=new ArrayList<>(),kept=new ArrayList<>();
                for(int i=0;i<COUNT;i++) {
                    float score=.32f;
                    int label=-1;
                    for(int k=0;k<LABELS.length;k++) {
                        float v=boxes.get((k+4)*COUNT+i);
                        if(v>score) { score=v; label=k; }
                    }
                    if(label>=0) candidates.add(new Detection(boxes,i,label,score));
                }
                candidates.sort((a,d)->Float.compare(d.score,a.score));
                for(Detection d:candidates) {
                    boolean duplicate=false;
                    for(Detection other:kept) if(d.overlaps(other)) { duplicate=true; break; }
                    if(!duplicate && d.locate(boxes,proto,left,top,w,h)) kept.add(d);
                    if(kept.size()>=48) break;
                }
                kept.sort(Comparator.comparingDouble((Detection d)->d.y).thenComparingDouble(d->d.x));
                for(Detection d:kept) {
                    String anchor="";
                    for(Detection surface:kept) if(surface!=d && surface.supports(d)) {
                        anchor=LABELS[surface.label];
                        break;
                    }
                    scene.add(LABELS[d.label],d.x,d.y,d.base,anchor);
                }
            }
        }
    }

    private static final class Detection {
        final int index,label;
        final float score;
        final RectF box;
        float x,y,base;
        int foot;
        BitSet mask;
        boolean supports(Detection other) {
            if(mask==null || box.width()*box.height()<1.5f*other.box.width()*other.box.height()) return false;
            int u=other.foot%MASK,v=other.foot/MASK,hits=0;
            for(int j=v+1;j<=Math.min(MASK-1,v+6);j++)
                for(int k=Math.max(0,u-4);k<=Math.min(MASK-1,u+4);k++)
                    if(mask.get(j*MASK+k)) hits++;
            return hits>=16;
        }
        Detection(FloatBuffer data,int i,int label,float score) {
            this.index=i; this.label=label; this.score=score;
            float cx=data.get(i),cy=data.get(COUNT+i),rx=data.get(2*COUNT+i)/2,ry=data.get(3*COUNT+i)/2;
            box=new RectF(cx-rx,cy-ry,cx+rx,cy+ry);
        }
        boolean overlaps(Detection other) {
            RectF r=new RectF(box),s=other.box;
            if(!r.intersect(s)) return false;
            float both=r.width()*r.height();
            return both/(box.width()*box.height()+s.width()*s.height()-both)>(label==other.label?.5f:.82f);
        }
        // Use the centroid of foreground pixels, excluding letterbox padding.
        boolean locate(FloatBuffer data,FloatBuffer proto,int left,int top,int w,int h) {
            float[] coefficients=new float[32];
            for(int i=0;i<32;i++) coefficients[i]=data.get((84+i)*COUNT+index);
            if(label==56 || label==57 || label==59 || label==60) mask=new BitSet(MASK*MASK);
            int count=0,lowest=-1,sum=0,width=0;
            for(int v=Math.max(0,(int)(Math.max(top,box.top)/4));v<MASK && 4*v+2<Math.min(top+h,box.bottom);v++)
                for(int u=Math.max(0,(int)(Math.max(left,box.left)/4));u<MASK && 4*u+2<Math.min(left+w,box.right);u++) {
                    int px=u*4+2,py=v*4+2;
                    if(px<left || py<top || !box.contains(px,py)) continue;
                    float value=0;
                    for(int i=0;i<32;i++) value+=coefficients[i]*proto.get(i*MASK*MASK+v*MASK+u);
                    if(value>0) {
                        x+=px-left; y+=py-top; count++;
                        if(mask!=null) mask.set(v*MASK+u);
                        if(v!=lowest) { lowest=v; sum=0; width=0; }
                        sum+=u; width++;
                    }
                }
            if(count<4) return false;
            x/=count*w; y/=count*h;
            foot=lowest*MASK+sum/width;
            base=(lowest*4+2-top)/(float)h;
            return true;
        }
    }
}
