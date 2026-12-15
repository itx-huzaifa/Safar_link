"""Separate date/aggregation rewrites and each Q1 index, without forcing plans."""

import argparse
from pathlib import Path

from backend.app.database import sqlserver_connection
from data_generation.common import save_json
from query_optimization import indexes
from query_optimization.measure import equivalent,measure_pair,timestamp
from scripts.infra_common import ROOT
from scripts.initialize_schema import application_database


def run(output,repeats):
    result={'captured_at':timestamp(),'queries':{},'status':'running',
            'method':'Separate components with seven warm repetitions; index DDL is outside timings; no plan forcing.'}
    with sqlserver_connection(database=application_database(),autocommit=True,timeout=180) as connection:
        cursor=connection.cursor(); cursor.execute(indexes.SETTINGS); indexes.validate_inventory(cursor)
        initial=indexes.retained_keys()
        try:
            indexes.drop(cursor,initial)
            for query in ('q1','q2'):
                variants={name:(ROOT/'query_optimization/sql'/f'{query}_{name}.sql').read_text() for name in ('baseline','date_only','aggregate_only')}
                measured=measure_pair(connection,variants,output/query/'no_extra_indexes',repeats=repeats)
                reference=measured['baseline']['plan_capture']
                if any(not equivalent(reference,v['plan_capture']) for v in measured.values()):
                    raise ValueError('Component rewrite changed results')
                result['queries'][query]={'rewrites':{name:value['summary'] for name,value in measured.items()},'index_components':{}}
                if query=='q1':
                    for key in indexes.QUERY_INDEXES['q1']:
                        indexes.create(cursor,[key])
                        isolated=measure_pair(connection,{key:variants['baseline']},output/query/key,repeats=repeats)[key]
                        if not equivalent(reference,isolated['plan_capture']):raise ValueError('Isolated index changed results')
                        result['queries'][query]['index_components'][key]=isolated['summary']
                        indexes.drop(cursor,[key])
                save_json(output/'ablation.json',result)
        finally:
            indexes.drop(cursor,list(indexes.DEFINITIONS)); indexes.create(cursor,initial)
    result['status']='passed';save_json(output/'ablation.json',result)
    print(result)


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output',type=Path,default=ROOT/'evidence/phase6_ablation')
    parser.add_argument('--repeats',type=int,default=7)
    args=parser.parse_args();run(args.output,args.repeats)


if __name__=='__main__':main()
