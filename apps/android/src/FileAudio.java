package com.heterokb.mobile;

import android.content.Context;
import android.media.*;
import android.net.Uri;
import java.io.IOException;
import java.nio.*;
import java.util.concurrent.CancellationException;

final class FileAudio {
    private final Context activity;
    private static final int RATE=16000;
    private long phase;
    private double weighted;
    long duration;
    FileAudio(Context context) { activity=context; }
    private void check() {
        if(Thread.currentThread().isInterrupted()) throw new CancellationException();
    }
    void accept(VoiceGate segments,ShortBuffer pcm,int channels,int rate) throws IOException {
        if(channels<1 || channels>8 || rate<8000 || rate>192000) throw new IllegalArgumentException();
        check();
        while(pcm.remaining()>=channels) {
            int sum=0;
            for(int i=0;i<channels;i++) sum+=pcm.get();
            float value=sum/(channels*32768f);
            // Integrate fractional source frames when downmixing to 16 kHz.
            double sample=value;
            long remaining=RATE;
            while(remaining>0) {
                long slice=Math.min(rate-phase,remaining);
                weighted+=sample*slice;
                phase+=slice;
                remaining-=slice;
                if(phase!=rate) break;
                value=(float)(weighted/rate);
                phase=0;
                weighted=0;
                segments.sample(value);
            }
        }
    }

    void decode(Uri uri,VoiceGate segments) throws Exception {
        MediaExtractor source=new MediaExtractor();
        MediaCodec codec=null;
        try {
            source.setDataSource(activity,uri,null);
            MediaFormat format=null;
            for(int i=0;i<source.getTrackCount();i++) {
                MediaFormat candidate=source.getTrackFormat(i);
                if(candidate.getString(MediaFormat.KEY_MIME).startsWith("audio/")) {
                    format=candidate;
                    source.selectTrack(i);
                    break;
                }
            }
            if(format==null)
                throw new IllegalArgumentException();
            duration=format.getLong(MediaFormat.KEY_DURATION,0)/1000;
            String mime=format.getString(MediaFormat.KEY_MIME);
            if("audio/raw".equals(mime)) {
                ByteBuffer raw=ByteBuffer.allocateDirect(1024*1024);
                for(;;) {
                    raw.clear();
                    int n=source.readSampleData(raw,0);
                    if(n<0) break;
                    raw.position(0).limit(n);
                    acceptPcm(segments,format,raw);
                    if(!source.advance()) break;
                }
                return;
            }
            codec=MediaCodec.createDecoderByType(mime);
            codec.configure(format,null,null,0);
            codec.start();
            MediaCodec.BufferInfo info=new MediaCodec.BufferInfo();
            boolean ended=false;
            int stalls=0;
            for(;;) {
                check();
                if(!ended) {
                    int i=codec.dequeueInputBuffer(10000);
                    if(i>=0) {
                        int n=source.readSampleData(codec.getInputBuffer(i),0);
                        ended=n<0;
                        codec.queueInputBuffer(i,0,Math.max(n,0),ended?0:source.getSampleTime(),
                            ended?MediaCodec.BUFFER_FLAG_END_OF_STREAM:0);
                        if(!ended) source.advance();
                        stalls=0;
                    }
                }
                int i=codec.dequeueOutputBuffer(info,10000);
                if(i>=0) {
                    stalls=0;
                    try {
                        if(info.size>0) acceptPcm(segments,codec.getOutputFormat(i),codec.getOutputBuffer(i));
                    } finally { codec.releaseOutputBuffer(i,false); }
                    if((info.flags&MediaCodec.BUFFER_FLAG_END_OF_STREAM)!=0) break;
                } else if(++stalls>500) throw new IOException();
            }
        } finally {
            source.release();
            if(codec!=null) codec.release();
        }
    }

    private void acceptPcm(VoiceGate segments,MediaFormat format,ByteBuffer data) throws IOException {
        if(format.getInteger(MediaFormat.KEY_PCM_ENCODING,AudioFormat.ENCODING_PCM_16BIT)!=AudioFormat.ENCODING_PCM_16BIT)
            throw new IllegalArgumentException();
        accept(segments,data.order(ByteOrder.LITTLE_ENDIAN).asShortBuffer(),
            format.getInteger(MediaFormat.KEY_CHANNEL_COUNT),format.getInteger(MediaFormat.KEY_SAMPLE_RATE));
    }
}

