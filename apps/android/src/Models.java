package com.heterokb.mobile;

import android.content.Context;
import java.io.*;
import java.net.*;
import java.security.*;
import java.util.*;
import javax.net.ssl.HttpsURLConnection;

/** Downloads only the fixed model revisions below. Never load a partial model. */
final class Models {
    static final Models ocr=new Models("ocr",
        "/packages/ba/12/1e5497183bdbe782dbb91bad1d0d2297dba4d2831b2652657f7517bfc6df/rapidocr_onnxruntime-1.4.4-py3-none-any.whl",
        "ocr144",new String[]{"ocr.zip"},new long[]{14915192},
        new String[]{"971d7d5f223a7a808662229df1ef69893809d8457d834e6373d3854bc1782cbf"});
    // Installing OCR for a single photo must not enable background album OCR.
    static final Models photoOcr=new Models("photo-ocr",ocr.repo,"photo-ocr144",ocr.names,ocr.sizes,ocr.hashes);
    static Models photoText(Context c) { return ocr.status(c)==100?ocr:photoOcr; }
    static final Models objects=new Models("objects","mobilint/YOLOv8n-seg",
        "c0a57c1c4851048fe39a0b0d6523e58c3b435953",new String[]{"yolov8n-seg.onnx"},new long[]{13834790},
        new String[]{"cb1e689c548b3fa019691c9c1762f38a76276981ce75d31f6c5aae396dbff78b"});
    static final Models visual=new Models("visual","Xenova/dinov2-small",
        "c2bb04a51fab207c420665f1946016107bffc701",new String[]{"model_quantized.onnx"},new long[]{24451943},
        new String[]{"3afdc8bc63b50558d6e5770f5b799bb82455c2311183a2de43803f343a29d917"});
    static final Models scene=new Models("scene","Xenova/segformer-b0-finetuned-ade-512-512",
        "d3e5499fa8701ff0453ca940a8dfeae39b2f1504",new String[]{"model.onnx"},new long[]{15335446},
        new String[]{"3e5c18a4be395f16646438d54c42377ddc202edfa33d5eced0c9506de75c44c2"});
    static final Models detector=new Models("detector","/models/RapidAI/RapidOCR/resolve/v3.10.0/onnx/PP-OCRv5/det/",
        "photo-det5",new String[]{"ch_PP-OCRv5_det_mobile.onnx"},new long[]{4819576},
        new String[]{"4d97c44a20d30a81aad087d6a396b08f786c4635742afc391f6621f5c6ae78ae"});
    File file(Context c) throws IOException {
        File f=new File(folder(c),names[0]);
        if(f.length()!=sizes[0]) throw new IOException();
        return f;
    }
    static File ocrFile(Context c) { return new File(ocr.folder(c),"ocr.zip"); }
    private static final Models base=new Models("speech","sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17",
        "2365baeacb507f821a0c8120fcee3d484dba7a07",
        new String[]{"tokens.txt","model.int8.onnx"},new long[]{315894,239233841},new String[]{
        "f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc",
        "c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51"});
    private static final Models english=new Models("conference","sherpa-onnx-nemo-parakeet-tdt-0.6b-v2-int8",
        "84b478d541cdbf0c296a7ab5f1e20a6f8f998114",
        new String[]{"tokens.txt","decoder.int8.onnx","joiner.int8.onnx","encoder.int8.onnx"},
        new long[]{9384,7257753,1739080,652282309},new String[]{
        "ec182b70dd42113aff6c5372c75cac58c952443eb22322f57bbd7f53977d497d",
        "4d097bae3bac5c96018d5293ba39f1b657296102b142affda40378f38b020f41",
        "77a29f3e5ac7d37074e0af465391b80f314015d5b97f0f90c6c7767f1d56f428",
        "92a10bd9c23936ea0566c29f963bc57c2a5df4261b6a8921c39abea66557ca8b"});
    private final String asset,repo,revision;
    private final String[] names,hashes;
    private final long[] sizes;
    private volatile int progress=-1;
    private volatile boolean cancel;
    private volatile Thread worker;

    private Models(String asset,String repo,String revision,String[] names,long[] sizes,String[] hashes) {
        this.asset=asset; this.repo=repo; this.revision=revision;
        this.names=names; this.sizes=sizes; this.hashes=hashes;
    }
    static Models get(boolean en) { return en?english:base; }
    private File folder(Context c) { return new File(c.getFilesDir(),"asr-"+revision); }
    private boolean bundled(Context c) {
        if(this!=base && this!=english) return false;
        try(InputStream ignored=c.getAssets().open(asset+"/tokens.txt")) { return true; }
        catch(IOException e) { return false; }
    }
    static String path(Context c,boolean en) {
        Models m=get(en);
        return m.bundled(c)?m.asset+"/":m.folder(c).getAbsolutePath()+"/";
    }
    int status(Context c) {
        if(bundled(c)) return 100;
        File dir=folder(c);
        for(int i=0;i<names.length;i++)
            if(new File(dir,names[i]).length()!=sizes[i]) return progress;
        return 100;
    }
    synchronized void download(Context context,boolean stop) {
        if(stop) { cancel=true; return; }
        Context c=context.getApplicationContext();
        if(worker!=null || status(c)==100) return;
        cancel=false;
        progress=0;
        worker=new Thread(()->{
            try { fetch(folder(c)); }
            catch(Exception e) { progress=cancel?-1:-2; }
            finally { worker=null; }
        },"model-download");
        worker.start();
    }
    private void fetch(File dir) throws Exception {
        if(!dir.mkdirs() && !dir.isDirectory()) throw new IOException();
        long total=0,done=0;
        for(long n:sizes) total+=n;
        for(int i=0;i<names.length;i++) {
            File target=new File(dir,names[i]), part=new File(dir,names[i]+".part");
            if(target.length()!=sizes[i]) {
                if(part.length()>sizes[i] && !part.delete()) throw new IOException();
                if(dir.getUsableSpace()<sizes[i]-part.length()+10000000) throw new IOException();
                String[] hosts=this==detector?new String[]{"www.modelscope.cn","modelscope.cn"}:
                    this==ocr || this==photoOcr?new String[]{"mirrors.cloud.tencent.com/pypi","mirrors.aliyun.com/pypi",
                    "mirrors.tuna.tsinghua.edu.cn/pypi/web","files.pythonhosted.org"}:
                    new String[]{"hf-mirror.com","huggingface.co"};
                for(String host:hosts) {
                    if(cancel) throw new InterruptedIOException();
                    try {
                        String path;
                        if(this==ocr || this==photoOcr) path=repo;
                        else if(this==detector) path=repo+names[i];
                        else path=(this==objects || this==scene || this==visual?"/":"/csukuangfj/")+repo+"/resolve/"+
                            revision+(this==scene || this==visual?"/onnx/":"/")+names[i];
                        if(part.length()<sizes[i]) transfer("https://"+host+path,part,sizes[i],done,total);
                        if(!verified(part,hashes[i])) {
                            if(!part.delete()) throw new IOException();
                            continue;
                        }
                        if(cancel || !part.renameTo(target)) throw new IOException();
                        break;
                    } catch(IOException ignored) { /* keep prefix for next origin or retry */ }
                }
                if(target.length()!=sizes[i]) throw new IOException();
            }
            done+=sizes[i];
        }
        progress=-1;
    }
    private void transfer(String url,File part,long size,long done,long total) throws IOException {
        HttpsURLConnection c=(HttpsURLConnection)new URL(url).openConnection();
        try {
            long offset=part.length();
            c.setConnectTimeout(12000);
            c.setReadTimeout(25000);
            c.setRequestProperty("Accept-Encoding","identity");
            if(offset>0) c.setRequestProperty("Range","bytes="+offset+"-");
            int code=c.getResponseCode();
            if(code==200) offset=0;
            else if(code!=206 || !("bytes "+offset+"-"+(size-1)+"/"+size).equals(c.getHeaderField("Content-Range")))
                throw new IOException();
            try(InputStream in=c.getInputStream(); OutputStream out=new FileOutputStream(part,offset>0)) {
                byte[] b=new byte[65536];
                for(int n;(n=in.read(b))!=-1;) {
                    if(cancel || (offset+=n)>size) throw new IOException();
                    out.write(b,0,n);
                    progress=(int)Math.min(99,100*(done+offset)/total);
                }
                if(offset!=size) throw new IOException();
            }
        } finally { c.disconnect(); }
    }
    private boolean verified(File f,String hash) throws Exception {
        MessageDigest h=MessageDigest.getInstance("SHA-256");
        try(InputStream in=new FileInputStream(f)) {
            byte[] b=new byte[65536];
            for(int n;(n=in.read(b))!=-1;) {
                if(cancel) throw new InterruptedIOException();
                h.update(b,0,n);
            }
        }
        return String.format(Locale.US,"%064x",new java.math.BigInteger(1,h.digest())).equals(hash);
    }
}
