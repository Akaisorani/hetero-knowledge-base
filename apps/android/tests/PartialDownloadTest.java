package com.heterokb.mobile;

import java.io.*;
import java.net.HttpURLConnection;
import java.nio.file.Files;
import java.util.Arrays;

/** Standalone JDK test. Uses no Android device, network or real update package. */
public final class PartialDownloadTest {
    private static final class Reply extends HttpURLConnection {
        final byte[] body;
        final String range;
        long length=-1;
        Reply(String range,byte[] body) {
            super(null);
            this.range=range;
            this.body=body;
        }
        public int getResponseCode(){return range==null?200:206;}
        public long getContentLengthLong(){return length;}
        public String getHeaderField(String key){return range;}
        public InputStream getInputStream(){return new ByteArrayInputStream(body);}
        public void connect(){}
        public void disconnect(){}
        public boolean usingProxy(){return false;}
    }
    private static void expect(File f,byte[] data) throws Exception {
        if(!Arrays.equals(data,Files.readAllBytes(f.toPath()))) throw new AssertionError();
    }
    private static void reject(File f,Reply reply,long total,Class<?> failure) throws Exception {
        try {
            PartialDownload.append(reply,f,total,()->false,k->{});
            throw new AssertionError("expected "+failure);
        } catch(IOException e) { if(e.getClass()!=failure) throw e; }
    }
    public static void main(String[] args) throws Exception {
        byte[] data=new byte[5*1024*1024+7];
        new java.util.Random(41).nextBytes(data);
        byte[] start=Arrays.copyOf(data,70001);
        int begin=start.length,end=data.length;
        File part=File.createTempFile("hkb-download-", ".part");
        try {
            reject(part,new Reply(null,start),end,EOFException.class);
            expect(part,start);
            // Range ignored, then another disconnect before the old checkpoint.
            reject(part,new Reply(null,Arrays.copyOf(data,50000)),end,EOFException.class);
            expect(part,start);
            reject(part,new Reply("bytes 0-"+(end-1)+"/"+end,data),end,IOException.class);
            Reply wrong=new Reply(null,data);
            wrong.length=end+1;
            reject(part,wrong,end,IOException.class);
            expect(part,start);
            Reply ranged=new Reply("bytes "+begin+"-"+(end-1)+"/"+end,
                Arrays.copyOfRange(data,begin,end));
            ranged.length=end-begin;
            try {
                PartialDownload.append(ranged,part,end,()->true,k->{});
                throw new AssertionError();
            } catch(InterruptedIOException expected) {}
            expect(part,start);
            PartialDownload.append(ranged,part,end,()->false,k->{});
            expect(part,data);
            Files.write(part.toPath(),start);
            long[] progress={begin};
            PartialDownload.append(new Reply(null,data),part,end,()->false,k->{
                if(k<progress[0]) throw new AssertionError();
                progress[0]=k;
            });
            expect(part,data);
            Files.write(part.toPath(),start);
            long[] space={0};
            File root=new File(part.getParent()){
                public long getUsableSpace(){return space[0];}
            };
            File limited=new File(root,part.getName()){
                public File getParentFile(){return root;}
            };
            reject(limited,ranged,end,PartialDownload.LowSpace.class);
            expect(part,start);
            space[0]=PartialDownload.RESERVE+end-begin;
            try {
                PartialDownload.append(ranged,limited,end,()->false,k->space[0]=0);
                throw new AssertionError();
            } catch(PartialDownload.LowSpace expected) {}
            if(part.length()!=begin+4*1024*1024) throw new AssertionError();
            expect(part,Arrays.copyOf(data,(int)part.length()));
            System.out.println("PASS disconnect, Range, cancellation, progress, low disk before and during download");
        } finally {Files.delete(part.toPath());}
    }
}
