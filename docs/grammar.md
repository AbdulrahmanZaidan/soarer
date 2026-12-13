# Grammar

This is the grammar the parser in `compiler/soarer/parser.py` implements, in EBNF.
`{ x }` means zero or more, `[ x ]` optional, `|` alternatives; terminals are quoted.
`NL` is a line break that ends a statement (line breaks inside brackets, or after an
operator or comma, do not end statements).

## Lexical structure

```text
comment     = "--" { any character except newline } ;
identifier  = letter { letter | digit | "_" } ;      (* letter includes "_" *)
integer     = digits | "0x" hexdigits | "0b" bindigits ;   (* "_" separators allowed *)
float       = digits "." digits [ ("e"|"E") ["+"|"-"] digits ] ;
number      = (integer | float) [ "i8"|"i16"|"i32"|"i64"|"u8"|"u16"|"u32"|"u64"|"f32"|"f64" ] ;
char        = "'" ( character | escape ) "'" ;
string      = '"' { character | escape | "$" identifier | "${" expr "}" } '"'
            | 'r"' { character } '"'
            | '"""' { any } '"""' ;                  (* common indentation is removed *)
escape      = "\" ( "n" | "t" | "r" | "0" | "\" | '"' | "'" | "$" | "u{" hexdigits "}" ) ;
```

Keywords (reserved): `address alias alloc and as ask attempt by choices default defer each
empty end fail false fixed foreign free from give in into is loop match me not object or
otherwise parallel recover ref shape show sizeof skip spawn stop task times to trait true
unsafe until use value wait when while yield`.

## Program structure

```text
program     = { NL } { statement { NL } } EOF ;
block       = { NL } { statement { NL } } ;          (* closed by "end", "otherwise" or "recover" *)
statement   = { attribute } ( declaration | control | simple ) ;
attribute   = "@" identifier [ "(" args ")" ] ;

declaration = task_decl | type_decl | choices_decl | alias_decl | fixed_decl | use_decl | foreign_decl ;
task_decl   = "task" task_name [ type_params ] "(" [ params ] ")" [ "->" type ]
              ( "=>" expr | NL block "end" ) ;
task_name   = identifier | operator_name ;
operator_name = "+" | "-" | "*" | "/" | "%" | "**" | "==" | "<" | "[]" | "&" | "|" | "^" | "<<" | ">>" | "~" ;
params      = param { "," param } ;
param       = [ "ref" ] identifier [ ":" type [ "..." ] ] [ "=" expr ] ;
type_params = "<" identifier [ ":" type ] { "," identifier [ ":" type ] } ">" ;

type_decl   = ( "object" | "shape" | "trait" ) identifier [ type_params ]
              [ "from" type { "," type } ] NL { member NL } "end" ;
member      = field | task_decl ;
field       = identifier ":" type [ "=" expr ] | identifier "=" expr ;
choices_decl = "choices" identifier [ type_params ] NL
              { identifier [ "(" field_list ")" ] [ "=" expr ] NL } "end" ;
alias_decl  = "alias" identifier [ type_params ] "=" type ;
fixed_decl  = "fixed" identifier [ ":" type ] "=" expr ;
use_decl    = "use" ( module_path | string ) [ "as" identifier ] ;
module_path = identifier { "." identifier } ;
foreign_decl = "foreign" [ string ] NL { { attribute } "task" identifier "(" [ params ] ")" [ "->" type ] NL } "end" ;
```

## Statements

```text
control     = when_stmt | loop_stmt | each_stmt | match_stmt | attempt_stmt
            | parallel_stmt | unsafe_stmt ;
when_stmt   = "when" expr ( [ "=>" ] simple
                          | NL block { "otherwise" "when" expr NL block } [ "otherwise" NL block ] "end" ) ;
loop_stmt   = "loop" ( expr "times"
                     | identifier "from" expr ( "to" | "until" ) expr [ "by" expr ]
                     | "while" expr
                     | "until" expr ) NL block "end" ;
each_stmt   = "each" identifier [ "," identifier ] "in" expr NL block "end" ;
match_stmt  = "match" expr NL { arm NL } "end" ;
arm         = ( pattern { "," pattern } [ "when" expr ] | "default" ) "=>" ( expr | simple | NL block "end" ) ;
pattern     = literal | literal ( ".." | "..<" ) literal | "empty" | "_"
            | identifier [ ":" type ]                       (* binding, or type test *)
            | identifier "(" pattern { "," pattern } ")"     (* choices variant *)
            | "(" pattern { "," pattern } ")" ;             (* tuple *)
attempt_stmt = "attempt" NL block "recover" [ identifier ] NL block "end" ;
parallel_stmt = "parallel" ( each_stmt | loop_stmt | NL block "end" ) ;
unsafe_stmt = "unsafe" NL block "end" ;

simple      = "show" [ expr { "," expr } ]
            | "ask" [ expr ] "into" target [ ":" type ]
            | "give" [ expr ] | "stop" | "skip"
            | "fail" expr | "free" expr | "defer" ( simple | NL block "end" )
            | "wait" expr
            | target { "," target } "=" expr { "," expr }   (* declaration or assignment *)
            | identifier ":" type [ "=" expr ]               (* typed declaration *)
            | target compound_op expr
            | "value" expr "=" expr
            | expr ;                                         (* expression statement *)
compound_op = "+=" | "-=" | "*=" | "/=" | "%=" | "&=" | "|=" | "^=" | "<<=" | ">>=" | "**=" ;
```

## Expressions

Binary operators, from lowest to highest precedence (all left-associative except `**`):

| Level | Operators |
|---|---|
| 1 | `??` |
| 2 | `or` |
| 3 | `and` |
| 4 | `not` (prefix) |
| 5 | `== != < > <= >= is in` |
| 6 | `.. ..<` |
| 7 | `\|` |
| 8 | `^` |
| 9 | `&` |
| 10 | `<< >>` |
| 11 | `+ -` |
| 12 | `* / %` |
| 13 | `as` |
| 14 | prefix `-`, `~`, `address`, `value`, `sizeof` |
| 15 | `**` (right-associative) |

```text
expr        = lambda | when_expr | match_expr | binary ;
when_expr   = "when" expr "=>" expr { "otherwise" "when" expr "=>" expr } "otherwise" expr ;
match_expr  = "match" expr NL { arm NL } "end" ;
lambda      = identifier "=>" expr
            | "(" [ params ] ")" "=>" expr
            | "task" "(" [ params ] ")" [ "->" type ] ( "=>" expr | NL block "end" ) ;
unary       = ( "-" | "~" | "not" | "address" | "value" ) unary | postfix ;
postfix     = primary { "(" [ args ] ")" | "[" expr "]" | "." identifier | "?" } ;
args        = arg { "," arg } ;
arg         = [ identifier ":" ] expr ;
primary     = number | string | char | "true" | "false" | "empty" | "me"
            | identifier [ "<" type { "," type } ">" ]
            | "(" expr ")" | "(" expr "," [ expr { "," expr } ] ")"     (* tuple *)
            | "[" [ expr { "," expr } ] "]"
            | "{" [ expr ":" expr { "," expr ":" expr } ] "}"           (* map *)
            | "{" expr { "," expr } "}"                                 (* set *)
            | "alloc" type | "sizeof" "(" type ")" | "spawn" "(" expr ")"
            | "wait" expr ;
```

## Types

```text
type        = type_atom { "|" type_atom } ;
type_atom   = base [ "?" ] ;
base        = identifier [ "<" type { "," type } ">" ]   (* int, str, Vec2, Stack<int>, Future<T> *)
            | "[" type "]"                               (* list *)
            | "[" integer "]" type                       (* fixed array *)
            | "{" type ":" type "}"                      (* map *)
            | "{" type "}"                               (* set *)
            | "(" type { "," type } ")"                  (* tuple *)
            | "*" type                                   (* pointer *)
            | "task" "(" [ type { "," type } ] ")" [ "->" type ] ;
```
