import {PGlite} from '@electric-sql/pglite'
import readline from 'node:readline'

// Pass PostgreSQL bigint and JSONB straight through to Python without a JS Number round-trip.
class RawJSON { constructor(value){ this.value=value } }
const db=new PGlite({parsers:{3802:v=>new RawJSON(v),1700:v=>/^-?\d+$/.test(v)?BigInt(v):v}})
function encode(value){
  if(value instanceof RawJSON)return value.value
  if(typeof value==='bigint')return String(value)
  if(Array.isArray(value))return '['+value.map(encode).join(',')+']'
  return JSON.stringify(value ?? null)
}
for await (const line of readline.createInterface({input:process.stdin})){
 try{
   const [query,args]=JSON.parse(line)
   const o=args.length ? await db.query(query,args,{rowMode:'array'}) : (await db.exec(query,{rowMode:'array'})).at(-1)
   console.log(encode([o.rows,o.affectedRows]))
 }catch(e){console.log(JSON.stringify({error:e.message,detail:e.detail}))}
}
await db.close()
