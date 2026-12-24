package com.heterokb.mobile;

import java.text.Normalizer;
import java.util.*;
import java.util.regex.*;

/** Mixed Han bigrams and normalized word/number tokens, shared at index and query time. */
final class LocalTerms {
    private static final Pattern TOKEN=Pattern.compile("[\\p{IsHan}]+|[a-z0-9_]+|[\\p{L}\\p{N}&&[^\\p{IsHan}]]+");
    private static final Set<String> STOP=new HashSet<>(Arrays.asList(
        "什么","哪里","在哪","怎么","多少","如何","时候","请问","帮我","我的","一下","是不是","我们","时间","地点",
        "when","where","what","how","are","is","the","to","and","of","my","in","does","do","at","for"));
    // "碗在哪" has no bigram in common with an isolated object label "碗".
    private static final Pattern LOCATE_ONE=Pattern.compile("^(?:请问)?(?:我的)?([\\p{IsHan}])(?:放)?在哪(?:里|儿)?[?？。]?$");
    static String fold(String s){ return Normalizer.normalize(s,Normalizer.Form.NFKC).toLowerCase(Locale.ROOT); }
    static Set<String> tokens(String text,boolean query) {
        Set<String> out=new LinkedHashSet<>();
        Matcher m=TOKEN.matcher(fold(text));
        while(m.find()){
            String t=m.group();
            if(Character.UnicodeScript.of(t.codePointAt(0))==Character.UnicodeScript.HAN){
                for(int i=1;i<t.length();i++) out.add(t.substring(i-1,i+1));
                if(t.length()==1 && (!query || text.trim().length()==1)) out.add(t);
            } else out.add(t);
        }
        if(query) {
            Matcher one=LOCATE_ONE.matcher(text.trim());
            if(one.matches()) out.add(one.group(1));
            if(!STOP.containsAll(out)) out.removeAll(STOP);
        }
        return out;
    }
}
