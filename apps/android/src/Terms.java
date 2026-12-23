package com.heterokb.mobile;

import android.icu.text.Transliterator;
import java.util.*;
import java.util.regex.*;
import org.json.*;

/** Suggest (never silently apply) homophones already seen in the selected libraries. */
final class Terms {
    private static final Pattern HAN=Pattern.compile("[\\u3400-\\u9fff]{3,}");
    private final Transliterator roman=Transliterator.getInstance("Han-Latin; Latin-ASCII; Lower");
    private final Map<Character,String> syllables=new HashMap<>();

    private String key(String s) {
        StringBuilder code=new StringBuilder();
        for(char c:s.toCharArray()) {
            String syllable=syllables.get(c);
            if(syllable==null) {
                syllable=roman.transliterate(String.valueOf(c));
                syllables.put(c,syllable);
            }
            code.append(syllable).append('/');
        }
        return code.toString();
    }

    JSONArray suggest(JSONObject args) throws JSONException {
        String text=args.getString("text");
        String context=args.getString("context");
        JSONArray result=new JSONArray();
        if(text.length()>1500 || context.isEmpty()) return result;
        Set<String> seen=new HashSet<>();
        BitSet occupied=new BitSet(text.length());
        for(int n=6;n>=3;n--) {
            Map<String,String> words=new HashMap<>();
            Matcher candidates=HAN.matcher(context);
            while(candidates.find()) {
                for(int i=candidates.start();i+n<=candidates.end();i++) {
                    String word=context.substring(i,i+n);
                    words.putIfAbsent(key(word),word);
                }
            }
            Matcher spoken=HAN.matcher(text);
            while(spoken.find()) {
                for(int i=spoken.start();i+n<=spoken.end();i++) {
                    String original=text.substring(i,i+n);
                    String match=words.get(key(original));
                    if(match==null || original.equals(match) || context.contains(original)) continue;
                    if(!occupied.get(i,i+n).isEmpty()) continue;
                    // Drop shared leading particles. A change is suggested at most once.
                    int start=0;
                    while(n-start>4 && original.charAt(start)==match.charAt(start)) start++;
                    original=original.substring(start);
                    match=match.substring(start);
                    occupied.set(i,i+n);
                    boolean redundant=false;
                    for(String prior:seen) if(prior.contains(original)) redundant=true;
                    if(redundant) continue;
                    seen.add(original);
                    result.put(Relay.obj("from",original,"to",match));
                    if(result.length()==3) return result;
                }
            }
        }
        return result;
    }
}
