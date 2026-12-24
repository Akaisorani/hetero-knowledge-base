package com.heterokb.mobile;

import android.app.Activity;
import android.content.*;
import android.graphics.*;
import android.net.Uri;
import android.os.Bundle;
import android.provider.MediaStore;
import java.io.*;
import java.util.List;
import java.util.UUID;
import org.json.*;
import static com.heterokb.mobile.Relay.*;

/** One unsaved photo per activity. EXIF is applied by ImageDecoder and stripped on re-encode. */
final class PhotoCapture {
    static final int CAMERA=86,PICK=87;
    private static final int GRANT=Intent.FLAG_GRANT_READ_URI_PERMISSION|Intent.FLAG_GRANT_WRITE_URI_PERMISSION;
    private final Main activity;
    private volatile String camera;
    volatile boolean searching;
    private volatile String draft;
    private boolean query;
    private byte[] jpeg;
    // The bounded decoded image is for inference only. Never OCR the recompressed copy.
    private Bitmap original;

    PhotoCapture(Main activity) { this.activity=activity; }
    void restore(Bundle state) {
        searching=state!=null && state.getBoolean("searching");
        camera=state==null?null:state.getString("camera");
        File[] old=activity.getCacheDir().listFiles();
        if(old!=null) for(File f:old)
            if(f.getName().matches("capture-[0-9a-f-]{36}[.]jpg") && !f.equals(CameraFile.file(activity,camera))) f.delete();
    }
    void saveState(Bundle out) { out.putString("camera",camera); out.putBoolean("searching",searching); }
    void launch(boolean capture,boolean search) {
        searching=search;
        try {
            if(!capture) {
                activity.startActivityForResult(new Intent(Intent.ACTION_OPEN_DOCUMENT)
                    .addCategory(Intent.CATEGORY_OPENABLE).setType("image/*"),PICK);
                return;
            }
            camera=UUID.randomUUID().toString();
            if(!CameraFile.file(activity,camera).createNewFile()) throw new IOException();
            Uri uri=CameraFile.uri(activity,camera);
            Intent take=new Intent(MediaStore.ACTION_IMAGE_CAPTURE).putExtra(MediaStore.EXTRA_OUTPUT,uri).addFlags(GRANT);
            take.setClipData(ClipData.newRawUri("photo",uri));
            activity.startActivityForResult(take,CAMERA);
        } catch(Exception e) {
            cleanCamera();
            activity.send("toast('无法打开相机或文件选择器，请检查系统应用和存储空间')");
        }
    }
    private void cleanCamera() {
        if(camera==null) return;
        activity.revokeUriPermission(CameraFile.uri(activity,camera),GRANT);
        CameraFile.file(activity,camera).delete();
        camera=null;
    }
    String receive(int request,int result,Intent data) {
        try {
            if(result!=Activity.RESULT_OK) return null;
            ImageDecoder.Source source;
            if(request==CAMERA && camera!=null)
                source=ImageDecoder.createSource(CameraFile.file(activity,camera));
            else {
                Uri uri=data==null?null:data.getData();
                if(uri==null || !"content".equals(uri.getScheme())) throw new IOException();
                source=ImageDecoder.createSource(activity.getContentResolver(),uri);
            }
            Bitmap b=ImageDecoder.decodeBitmap(source,(decoder,info,src)->{
                int w=info.getSize().getWidth(),h=info.getSize().getHeight();
                float scale=Math.min(1,2048f/Math.max(w,h));
                decoder.setAllocator(ImageDecoder.ALLOCATOR_SOFTWARE);
                decoder.setTargetSize(Math.max(1,Math.round(w*scale)),Math.max(1,Math.round(h*scale)));
            });
            boolean retained=false;
            try {
                // Search queries stay in memory. Do not compress or persist a second copy.
                if(searching) {
                    synchronized(this) {
                        jpeg=null;
                        original=b;
                        query=true;
                        retained=true;
                        return draft=UUID.randomUUID().toString();
                    }
                }
                // Keep each encrypted SQLite cell within a CursorWindow.
                ByteArrayOutputStream out=new ByteArrayOutputStream();
                for(int quality:new int[]{90,78,62,45}) {
                    out.reset();
                    if(b.compress(Bitmap.CompressFormat.JPEG,quality,out) && out.size()<=1400000) {
                        synchronized(this) {
                            jpeg=out.toByteArray();
                            query=false;
                            original=b;
                            retained=true;
                            return draft=UUID.randomUUID().toString();
                        }
                    }
                }
                throw new IOException();
            } finally { if(!retained) b.recycle(); }
        } catch(Exception e) { activity.send("toast('无法读取照片，请重拍或选择另一张图片')"); return null; }
        finally { if(request==CAMERA) cleanCamera(); }
    }
    synchronized void clear() { draft=null; jpeg=null; original=null; }
    synchronized byte[] image(String id) throws Exception {
        return id.equals(draft) && !query?jpeg:PhoneStore.get(activity).photo(id);
    }

    private void index(PhoneStore store,ImageEncoder encoder,String id) throws Exception {
        byte[] bytes=store.photo(id);
        Bitmap b=BitmapFactory.decodeByteArray(bytes,0,bytes.length);
        if(b==null) throw new IOException();
        try { store.indexImage(id,encoder.encode(b)); }
        finally { b.recycle(); }
    }
    private void indexLater(String id) {
        if(Models.visual.status(activity)!=100 || activity.vision.isShutdown()) return;
        try {
            activity.vision.execute(()->{
                try(ImageEncoder encoder=new ImageEncoder(Models.visual.file(activity))) {
                    index(PhoneStore.get(activity),encoder,id);
                } catch(Exception ignored) { /* Missing rows are retried at search. */ }
            });
        } catch(java.util.concurrent.RejectedExecutionException ignored) { /* activity closing */ }
    }
    private boolean active(String id) {
        return id.equals(draft) && !Thread.currentThread().isInterrupted();
    }
    private JSONObject similar(String id,Bitmap b) throws Exception {
        PhoneStore store=PhoneStore.get(activity);
        try(ImageEncoder encoder=new ImageEncoder(Models.visual.file(activity))) {
            if(!active(id)) return obj();
            ImageFeatures needle=encoder.encode(b);
            List<String> todo=store.missingImages();
            int skipped=0;
            for(int i=0;i<todo.size();i++) {
                if(!active(id)) return obj();
                activity.send("imageProgress("+JSONObject.quote(id)+","+(i+1)+","+todo.size()+")");
                try { index(store,encoder,todo.get(i)); }
                catch(Exception e) { skipped++; }
            }
            return store.similarImages(needle,()->active(id)).put("skipped",skipped);
        } catch(Exception e) {
            throw new Failure("搜图未完成，请检查本机可用空间和搜图模型后重试");
        } finally {
            synchronized(this) { if(id.equals(draft)) clear(); }
        }
    }

    JSONObject handle(JSONObject a) throws Exception {
        String action=a.getString("action");
        if(action.equals("visual")) {
            if(a.has("stop")) Models.visual.download(activity,a.getBoolean("stop"));
            return obj("progress",Models.visual.status(activity));
        }
        Models text=Models.photoText(activity),objects=Models.objects;
        if(action.equals("download") || action.equals("status")) {
            if(action.equals("download")) {
                for(Models m:new Models[]{text,objects,Models.scene,Models.detector})
                    if(m.status(activity)!=100) m.download(activity,a.optBoolean("stop"));
            }
            return obj("ocr",text.status(activity),"objects",objects.status(activity),
                "scene",Models.scene.status(activity),"detector",Models.detector.status(activity));
        }
        Bitmap b;
        synchronized(this) {
            if(!a.getString("id").equals(draft)) throw new Failure("请重新选择照片");
            if(action.equals("discard")) { clear(); return obj(); }
            if(query!=action.equals("similar")) throw new Failure("照片用途不符，请重新选择");
            if(action.equals("save")) {
                PhoneStore.get(activity).savePhoto(draft,jpeg,a);
                indexLater(draft);
                clear();
                return obj();
            }
            b=original;
        }
        if(action.equals("similar")) return similar(a.getString("id"),b);
        if(!action.equals("analyze")) throw new Failure("未知操作");
        if(b==null) throw new Failure("照片读取失败");
        JSONObject result=obj();
        PhotoScene scene=new PhotoScene(new int[PhotoScene.N*PhotoScene.N]);
        if(Models.scene.status(activity)==100) {
            try { scene=ShelfModel.scene(Models.scene.file(activity),b); }
            catch(Exception e) { result.put("sceneError",true); }
        }
        if(objects.status(activity)==100) {
            try { ShelfModel.read(objects.file(activity),b,scene); }
            catch(Exception e) { result.put("objectError",true); }
        }
        result.put("objects",scene.summary());
        if(text.status(activity)==100) {
            PhoneOcr reader=null;
            if(Models.detector.status(activity)==100) {
                try { reader=new PhoneOcr(text.file(activity),Models.detector.file(activity)); }
                catch(Exception e) { result.put("detectorError",true); }
            }
            try(PhoneOcr ocr=reader!=null?reader:new PhoneOcr(text.file(activity))) {
                result.put("ocr",ocr.photo(b,scene));
                result.put("uncertain",ocr.uncertain);
            } catch(Exception e) { result.put("ocrError",true); }
        }
        return result;
    }
}
