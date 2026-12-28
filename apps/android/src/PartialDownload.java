package com.heterokb.mobile;

import java.io.*;
import java.net.HttpURLConnection;
import java.util.function.BooleanSupplier;
import java.util.function.LongConsumer;

/** Temporary bytes only. Callers verify the complete digest before promotion. */
final class PartialDownload {
    static final long RESERVE=10_000_000;
    static final class LowSpace extends IOException {}

    static void checkSpace(File part,long total) throws IOException {
        long count=part.length();
        if(count>total) throw new IOException();
        if(count<total && part.getParentFile().getUsableSpace()<total-count+RESERVE)
            throw new LowSpace();
    }

    static void append(HttpURLConnection conn,File part,long total,
                       BooleanSupplier stopped,LongConsumer progress) throws IOException {
        long count=part.length();
        int code=conn.getResponseCode();
        if(code!=200 && (code!=206 || !("bytes "+count+"-"+(total-1)+"/"+total)
                .equals(conn.getHeaderField("Content-Range")))) throw new IOException();
        long received=code==200?0:count;
        long length=conn.getContentLengthLong();
        if(length>=0 && length!=total-received) throw new IOException();
        checkSpace(part,total);
        progress.accept(count);
        // When an origin ignores Range, consume its duplicate prefix without
        // truncating the file. Another disconnect must not erase prior progress.
        try(InputStream in=conn.getInputStream(); OutputStream out=new FileOutputStream(part,true)){
            byte[] block=new byte[65536];
            long nextCheck=count+4*1024*1024;
            while(received<total){
                if(stopped.getAsBoolean()) throw new InterruptedIOException();
                int n=in.read(block);
                if(n<1 || n>total-received) throw new EOFException();
                int skip=(int)Math.min(n,count-received);
                received+=n;
                if(skip==n) continue;
                if(stopped.getAsBoolean()) throw new InterruptedIOException();
                if(count>=nextCheck){
                    checkSpace(part,total);
                    nextCheck=count+4*1024*1024;
                }
                out.write(block,skip,n-skip);
                count=received;
                progress.accept(count);
            }
        }
    }
}
