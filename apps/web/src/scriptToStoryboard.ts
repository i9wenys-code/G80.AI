export type SavedScript = {
  id:string; project_id:string|null;
  draft:{title:string;episodes:{title:string;logline:string;scenes:string[]}[]}
}
export const storyboardInputKey=(projectId:string|null)=>`80era.storyboardInput.${projectId??'_unassigned'}`
export const storyboardHandoffKey=(projectId:string|null)=>`80era.storyboardHandoff.${projectId??'_unassigned'}`
export function episodeScript(saved:SavedScript,index:number):string {
  const episode=saved.draft.episodes[index]
  if(!episode)throw new Error('所选集数不存在，请重新选择。')
  return [saved.draft.title,episode.title,episode.logline,...episode.scenes].filter(Boolean).join('\n\n')
}
