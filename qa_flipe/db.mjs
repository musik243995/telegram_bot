import {PGlite} from '@electric-sql/pglite'
import readline from 'node:readline'
const db=new PGlite()
for await (const line of readline.createInterface({input:process.stdin})){
 try{const [query,args]=JSON.parse(line); const o=args.length ? await db.query(query,args,{rowMode:'array'}) : (await db.exec(query,{rowMode:'array'})).at(-1); console.log(JSON.stringify([o.rows,o.affectedRows],(_,v)=>typeof v==="bigint"?Number(v):v))}
 catch(e){console.log(JSON.stringify({error:e.message,detail:e.detail}))}
}

await db.close()
