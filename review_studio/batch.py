"""Run the same local review workflow without Qt."""
import argparse
from pathlib import Path
from .engine import CASES, SAMPLE, SPEC, DEFAULTS, analysis_settings, analyze, new_case, sample_archive, read
from .agent import review_case


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    selection=parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--demo",action="store_true",help="Use the included battery cooling example")
    selection.add_argument("--source",type=Path)
    selection.add_argument("--case",type=Path,help="Reuse a previously analyzed local case")
    parser.add_argument("--description",type=Path)
    parser.add_argument("--archive",type=Path)
    parser.add_argument("--output",type=Path,default=CASES,help="Parent folder for a new case")
    parser.add_argument("--review","--cloud",dest="review",action="store_true",help="Let the configured model select inputs, run the tools and review the case")
    parser.add_argument("--action-limit",type=int,choices=range(1,9),help="Decision budget including the final report (default 8)")
    args=parser.parse_args()
    if args.case:
        folder=args.case
        if args.review:
            cfg=analysis_settings(read(folder/"case.json")["config"])
    else:
        if not args.demo and not args.description:
            parser.error("--source requires --description")
        if args.archive and args.review:
            parser.error("--archive is for local analysis; model review creates a fresh symbolic baseline")
        archive = args.archive or (sample_archive() if args.demo and not args.review else None)
        try:
            cfg=analysis_settings() if args.review else DEFAULTS
            folder=new_case(SAMPLE if args.demo else args.source,SPEC if args.demo else args.description,cfg,args.output,archive=archive)
        except (OSError,ValueError) as exc:
            parser.exit(2, str(exc)+"\n")
        diagnostics = read(folder/"case.json")["compile_check"]["diagnostics"]
        if diagnostics:
            print(diagnostics, flush=True)
        print(folder,flush=True)
        if not args.review:
            analyze(folder,archive,lambda name,*_:print(name,flush=True) if name!="translation_progress" else None)
    if args.review:
        if args.action_limit:cfg["action_limit"]=args.action_limit
        dest=review_case(folder,cfg,progress=lambda name,*_:print(name,flush=True) if name!="folder" else None)
        print(dest/"review.md")


if __name__=="__main__":
    main()
